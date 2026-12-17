"""Scoped Redis-style SQLite store with the JavaScript script-store wire schema.

Script-owned payloads use typed shared tables with explicit ownership, distinct
from unscoped data. Every write uses BEGIN IMMEDIATE. Reads retain one snapshot
across the metadata and payload queries and do not mutate expired entries.
"""
import contextvars
import inspect
import json
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager

from utils.script_identity import canonical_script_id, resolve_script_identity, script_storage_scope


MAX_SAFE_INTEGER = (1 << 53) - 1
_SCHEMA = (
    'CREATE TABLE IF NOT EXISTS script_store_records ('
    'script_id TEXT NOT NULL,name TEXT NOT NULL,type TEXT NOT NULL,value TEXT NOT NULL,'
    'expires_at INTEGER,revision INTEGER NOT NULL,PRIMARY KEY(script_id,name))',
    'CREATE TABLE IF NOT EXISTS script_store_revisions ('
    'script_id TEXT NOT NULL,name TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(script_id,name))',
)
_TABLES = {
    'string': 'store_strings', 'hash': 'store_hashes', 'list': 'store_lists',
    'set': 'store_sets', 'zset': 'store_sorted_sets',
}
_PAYLOAD_SCHEMA = {
    'store_keys': 'name TEXT PRIMARY KEY,type TEXT NOT NULL,expires_at INTEGER',
    'store_strings': 'name TEXT PRIMARY KEY,value BLOB',
    'store_hashes': 'name TEXT NOT NULL,field TEXT NOT NULL,value TEXT,PRIMARY KEY(name,field)',
    'store_lists': 'name TEXT NOT NULL,position INTEGER NOT NULL,value TEXT,PRIMARY KEY(name,position)',
    'store_sets': 'name TEXT NOT NULL,value TEXT NOT NULL,PRIMARY KEY(name,value)',
    'store_sorted_sets': 'name TEXT NOT NULL,value TEXT NOT NULL,score REAL NOT NULL,PRIMARY KEY(name,value)',
}
_UNSET = object()


def _ensure_payload_schema(database):
    """Upgrade existing shared tables without assigning an owner to global rows."""
    for table, definition in _PAYLOAD_SCHEMA.items():
        database.execute(f'CREATE TABLE IF NOT EXISTS {table} ({definition})')
        if not any(row[1] == 'script_id' for row in database.execute(f'PRAGMA table_info({table})')):
            database.execute(f'ALTER TABLE {table} ADD COLUMN script_id TEXT')
        database.execute(f'CREATE INDEX IF NOT EXISTS {table}_script_name ON {table}(script_id,name) '
                         'WHERE script_id IS NOT NULL')
    deletes = ''.join(f"DELETE FROM {table} WHERE script_id=OLD.script_id "
                      "AND name='script:'||OLD.script_id||':'||OLD.name;" for table in _PAYLOAD_SCHEMA)
    database.execute("CREATE TRIGGER IF NOT EXISTS script_payload_delete AFTER DELETE ON script_store_records "
                     "WHEN OLD.script_id<>'' AND OLD.value='null' BEGIN " + deletes + " END")



class ScriptStorageError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(f'{code} {message}')


def _text(value):
    if isinstance(value, bytes):
        return value.decode('utf-8')
    if value is None:
        return 'null'
    if value is True:
        return 'true'
    if value is False:
        return 'false'
    return str(value)


def _safe_integer(value, minimum=-MAX_SAFE_INTEGER):
    return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= MAX_SAFE_INTEGER


def _finite_number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except (TypeError, ValueError, OverflowError):
        return False


def _lexical(value):
    return value.encode('utf-8')


def _range(values, start, end):
    start, end = int(start), int(end)
    start = max(0, len(values) + start if start < 0 else start)
    end = len(values) + end if end < 0 else end
    return [] if end < start else values[start:end + 1]


def _glob(pattern):
    # Redis glob semantics, including backslash escaping, applied to names in
    # memory. SQL never receives a LIKE pattern or parses %, _ or escapes.
    source, expression, index = _text(pattern), '', 0
    while index < len(source):
        character = source[index]
        if character == '\\':
            index += 1
            expression += re.escape(source[index] if index < len(source) else '\\')
        elif character == '*':
            expression += '[\\s\\S]*'
        elif character == '?':
            expression += '[\\s\\S]'
        elif character == '[':
            end = index + 1
            if end < len(source) and source[end] in '^!':
                end += 1
            if end < len(source) and source[end] == ']':
                end += 1
            while end < len(source) and source[end] != ']':
                if source[end] == '\\' and end + 1 < len(source):
                    end += 1
                end += 1
            if end == len(source):
                expression += r'\['
            else:
                content = source[index + 1:end]
                negated = content.startswith(('^', '!'))
                if negated:
                    content = content[1:]
                body, position = '', 0
                while position < len(content):
                    item = content[position]
                    if item == '\\' and position + 1 < len(content):
                        position += 1
                        body += re.escape(content[position])
                    else:
                        body += '\\' + item if item in '\\][^' else item
                    position += 1
                part = '[' + ('^' if negated else '') + body + ']'
                try:
                    re.compile(part)
                except re.error:
                    part = re.escape(source[index:end + 1])
                expression += part
                index = end
        else:
            expression += re.escape(character)
        index += 1
    return re.compile(r'\A' + expression + r'\Z')


def _scan_options(options):
    result = {'count': 10, 'match': '*'}
    for index in range(0, len(options) - 1, 2):
        option = _text(options[index]).lower()
        if option == 'count':
            try:
                result['count'] = max(1, int(float(options[index + 1])) or 10)
            except (TypeError, ValueError, OverflowError):
                result['count'] = 10
        elif option == 'match':
            result['match'] = _text(options[index + 1])
    return result


def _scan(values, cursor, count):
    try:
        start = max(0, int(float(cursor)))
    except (TypeError, ValueError, OverflowError):
        start = 0
    page = values[start:start + count]
    return ['0' if start + len(page) >= len(values) else str(start + len(page)), page]


class ScriptDbStore:
    """A fixed resolved namespace; no execution identity or source mutation here.

    Use database_path for runtime threading. An injected connection is useful for
    synthetic tests; its lifetime and thread constraints belong to its caller.
    """
    def __init__(self, *, script_id, database=None, database_path=None, now=None):
        if not isinstance(script_id, str):
            raise TypeError('An explicit resolved script_id string is required')
        canonical = '' if script_id == '' else canonical_script_id(script_id)
        if canonical is None:
            raise TypeError('script_id must be a valid persistent UUID/Base62 or explicit empty project scope')
        if (database is None) == (database_path is None):
            raise TypeError('Exactly one SQLite connection or database path is required')
        if database is not None and not isinstance(database, sqlite3.Connection):
            raise TypeError('A synchronous SQLite connection is required')
        if database_path is not None and (not isinstance(database_path, str) or not database_path):
            raise TypeError('A database path is required')
        if now is not None and not callable(now):
            raise TypeError('now must be a function')
        self._script_id = canonical
        self._injected = database
        self._path = database_path
        self._now = now or (lambda: int(time.time() * 1000))
        self._active = contextvars.ContextVar(f'fast_script_db_{id(self)}', default=None)
        self._lock = threading.RLock()
        self._initialized_connection = None

    @property
    def script_id(self):
        return self._script_id

    def _clock(self):
        value = self._now()
        if not _safe_integer(value):
            raise ScriptStorageError('FAST_STORAGE_CLOCK', 'Clock must return safe integer milliseconds')
        return value

    @contextmanager
    def _connection(self, write=False, require_commit=False):
        active = self._active.get()
        if active is not None:
            if active[0] != threading.get_ident():
                raise ScriptStorageError('FAST_STORAGE_CONTEXT', 'A transaction cannot cross threads')
            if require_commit:
                # A returned revision must already be durable before a period object acknowledges it.
                raise ScriptStorageError('FAST_STORAGE_TRANSACTION', 'This save requires an independent committed transaction')
            yield active[1]
            return
        with self._lock:
            database = self._injected
            owned = database is None
            if owned:
                directory = os.path.dirname(self._path)
                if directory:
                    os.makedirs(directory, exist_ok=True)
                database = sqlite3.connect(self._path, timeout=5, isolation_level=None)
            token = None
            begun = False
            try:
                database.execute('PRAGMA busy_timeout=5000')
                if self._initialized_connection is not database:
                    if database.in_transaction:
                        raise ScriptStorageError('FAST_STORAGE_TRANSACTION', 'Injected SQLite connection already has a transaction')
                    database.execute('BEGIN IMMEDIATE')
                    try:
                        for statement in _SCHEMA:
                            database.execute(statement)
                        if self.script_id:
                            _ensure_payload_schema(database)
                        database.commit()
                    except BaseException:
                        database.rollback()
                        raise
                    if not owned:
                        self._initialized_connection = database
                database.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                begun = True
                token = self._active.set((threading.get_ident(), database))
                yield database
                if begun:
                    database.commit()
            except BaseException:
                if begun:
                    database.rollback()
                raise
            finally:
                if token is not None:
                    self._active.reset(token)
                if owned:
                    database.close()

    def _location(self, name):
        """The UUID in the physical name preserves the existing global primary keys."""
        return self.script_id, f'script:{self.script_id}:{_text(name)}'

    def _require_payload(self, database, name, kind):
        """Reject missing or mismatched markers instead of returning an empty collection."""
        location = self._location(name)
        key = database.execute('SELECT type,expires_at FROM store_keys WHERE script_id=? AND name=?', location).fetchone()
        if kind not in _TABLES or not key or key[0] != kind or key[1] is not None:
            raise ScriptStorageError('FAST_STORAGE_CORRUPT', f'Invalid scoped key: {_text(name)}')
        return location

    def _payload(self, database, name, kind):
        """Decode only the requested owner's rows, preserving Redis ordering."""
        location = self._require_payload(database, name, kind)
        if kind == 'string':
            row = database.execute('SELECT value FROM store_strings WHERE script_id=? AND name=?', location).fetchone()
            return row[0] if row else None
        if kind == 'hash':
            return dict(database.execute('SELECT field,value FROM store_hashes WHERE script_id=? AND name=? '
                                         'ORDER BY field', location))
        if kind == 'zset':
            return [list(row) for row in database.execute('SELECT value,score FROM store_sorted_sets '
                                                         'WHERE script_id=? AND name=? ORDER BY score,value', location)]
        order = 'position' if kind == 'list' else 'value'
        return [row[0] for row in database.execute(f'SELECT value FROM {_TABLES[kind]} '
                                                  f'WHERE script_id=? AND name=? ORDER BY {order}', location)]

    def _replace_payload(self, database, name, kind, value):
        """Replace a payload under the same write lease as its revision and metadata."""
        location = self._location(name)
        previous = self._raw(database, name)
        if previous and previous[1] == 'null':
            self._require_payload(database, name, previous[0])
            database.execute(f'DELETE FROM {_TABLES[previous[0]]} WHERE script_id=? AND name=?', location)
            database.execute('UPDATE store_keys SET type=? WHERE script_id=? AND name=?', (kind, *location))
        else:
            # Do not take over a physical name already used by a legacy/global caller.
            if any(database.execute(f'SELECT 1 FROM {table} WHERE name=? LIMIT 1', (location[1],)).fetchone()
                   for table in _PAYLOAD_SCHEMA):
                raise ScriptStorageError('FAST_STORAGE_CONFLICT', f'Physical key collision: {_text(name)}')
            database.execute('INSERT INTO store_keys(script_id,name,type,expires_at) VALUES(?,?,?,NULL)', (*location, kind))
        if kind == 'string':
            database.execute('INSERT INTO store_strings(script_id,name,value) VALUES(?,?,?)', (*location, value))
        elif kind == 'set':
            database.executemany('INSERT INTO store_sets(script_id,name,value) VALUES(?,?,?)',
                                 ((*location, item) for item in value))
        else:
            columns = {'hash': 'field,value', 'list': 'position,value', 'zset': 'value,score'}[kind]
            pairs = value.items() if kind == 'hash' else enumerate(value) if kind == 'list' else value
            database.executemany(f'INSERT INTO {_TABLES[kind]}(script_id,name,{columns}) VALUES(?,?,?,?)',
                                 ((*location, first, second) for first, second in pairs))

    def _raw(self, database, name):
        return database.execute('SELECT type,value,expires_at,revision FROM script_store_records '
                                'WHERE script_id=? AND name=?', (self.script_id, _text(name))).fetchone()

    def _read(self, database, name):
        raw = self._raw(database, name)
        if raw is None:
            return None
        if raw[2] is not None and not _safe_integer(raw[2]):
            raise ScriptStorageError('FAST_STORAGE_CORRUPT', f'Invalid expiration: {_text(name)}')
        if raw[2] is not None and raw[2] <= self._clock():
            return None
        kind, payload, expires, revision = raw
        try:
            value = self._payload(database, name, kind) if self.script_id and payload == 'null' else json.loads(payload)
        except (TypeError, ValueError) as error:
            raise ScriptStorageError('FAST_STORAGE_CORRUPT', f'Invalid JSON record: {_text(name)}') from error
        valid = (
            isinstance(value, str) if kind == 'string' else
            isinstance(value, dict) and all(isinstance(item, str) for item in value.values()) if kind == 'hash' else
            isinstance(value, list) and all(isinstance(item, list) and len(item) == 2 and isinstance(item[0], str)
                and _finite_number(item[1])
                for item in value) and len({item[0] for item in value}) == len(value) if kind == 'zset' else
            isinstance(value, list) and all(isinstance(item, str) for item in value)
                and (kind != 'set' or len(set(value)) == len(value)) if kind in ('list', 'set') else False
        )
        if not valid or not _safe_integer(revision, 1) or expires is not None and not _safe_integer(expires):
            raise ScriptStorageError('FAST_STORAGE_CORRUPT', f'Invalid {kind} record: {_text(name)}')
        return {'type': kind, 'value': value, 'expiresAt': expires, 'revision': revision}

    def _typed(self, database, name, kind):
        row = self._read(database, name)
        if row is not None and row['type'] != kind:
            raise ScriptStorageError('WRONGTYPE', f'Operation against a key holding the wrong kind of value: {_text(name)}')
        return row

    def _next_revision(self, database, name):
        ledger = database.execute('SELECT revision FROM script_store_revisions WHERE script_id=? AND name=?',
                                  (self.script_id, _text(name))).fetchone()
        current = self._raw(database, name)
        previous, present = ledger[0] if ledger else 0, current[3] if current else 0
        if not _safe_integer(previous, 0) or not _safe_integer(present, 0):
            raise ScriptStorageError('FAST_STORAGE_CORRUPT', f'Invalid revision: {_text(name)}')
        revision = max(previous, present) + 1
        if not _safe_integer(revision, 1):
            raise ScriptStorageError('FAST_STORAGE_REVISION_OVERFLOW', f'Revision overflow: {_text(name)}')
        database.execute('INSERT INTO script_store_revisions(script_id,name,revision) VALUES(?,?,?) '
                         'ON CONFLICT(script_id,name) DO UPDATE SET revision=excluded.revision',
                         (self.script_id, _text(name), revision))
        return revision

    def _write(self, database, name, kind, value, expires=None):
        if self.script_id:
            self._replace_payload(database, name, kind, value)
        return self._write_metadata(database, name, kind, value, expires)

    def _write_metadata(self, database, name, kind, value, expires, *, persist=False):
        """Advance the tombstone ledger and bind the key to its typed payload."""
        if (self.script_id and expires is None and not persist and _text(name).startswith('__')
                and _text(name) != '__names'):
            expires = self._expiration(86400)
        revision = self._next_revision(database, name)
        payload = 'null' if self.script_id else json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        database.execute('INSERT INTO script_store_records(script_id,name,type,value,expires_at,revision) VALUES(?,?,?,?,?,?) '
                         'ON CONFLICT(script_id,name) DO UPDATE SET type=excluded.type,value=excluded.value,'
                         'expires_at=excluded.expires_at,revision=excluded.revision',
                         (self.script_id, _text(name), kind, payload, expires, revision))
        return {'type': kind, 'value': value, 'expiresAt': expires, 'revision': revision}

    def _delete(self, database, name):
        if self._raw(database, name) is None:
            return 0
        self._next_revision(database, name)
        return database.execute('DELETE FROM script_store_records WHERE script_id=? AND name=?',
                                (self.script_id, _text(name))).rowcount

    def _expiration(self, seconds=_UNSET, fallback=None):
        if seconds is _UNSET:
            return fallback
        if seconds is None:
            return None
        try:
            number = float(seconds)
            expires = self._clock() + number * 1000
        except (TypeError, ValueError, OverflowError) as error:
            raise ScriptStorageError('FAST_STORAGE_INVALID_EXPIRY', 'Expiration must produce safe integer milliseconds') from error
        if not math.isfinite(expires) or not expires.is_integer() or abs(expires) > MAX_SAFE_INTEGER:
            raise ScriptStorageError('FAST_STORAGE_INVALID_EXPIRY', 'Expiration must produce safe integer milliseconds')
        return int(expires)

    def read_record(self, name):
        with self._connection() as database:
            return self._read(database, name)

    readRecord = read_record

    def get(self, name):
        with self._connection() as database:
            row = self._typed(database, name, 'string')
            return row['value'] if row else None

    getSync = get

    def set(self, name, value, expire_seconds=None):
        with self._connection(True) as database:
            self._write(database, name, 'string', _text(value), self._expiration(expire_seconds) if expire_seconds else None)
            return 'OK'

    def setex(self, name, seconds, value):
        with self._connection(True) as database:
            self._write(database, name, 'string', _text(value), self._expiration(seconds))
            return 'OK'

    def incr(self, name):
        with self._connection(True) as database:
            row = self._typed(database, name, 'string')
            if row and not re.fullmatch(r'-?\d+', row['value'], flags=re.ASCII):
                raise ScriptStorageError('ERR', f'Value is not an integer: {_text(name)}')
            current = int(row['value']) if row else 0
            value = current + 1
            if not _safe_integer(current) or not _safe_integer(value):
                raise ScriptStorageError('ERR', f'Value is not a safe integer: {_text(name)}')
            self._write(database, name, 'string', str(value), row['expiresAt'] if row else None)
            return value

    def delete(self, *names):
        with self._connection(True) as database:
            count = 0
            for name in names:
                count += int(self._read(database, name) is not None)
                self._delete(database, name)
            return count

    remove = delete

    def exists(self, name):
        return int(self.read_record(name) is not None)

    def type(self, name):
        row = self.read_record(name)
        return row['type'] if row else 'none'

    def expire(self, name, seconds):
        with self._connection(True) as database:
            row = self._read(database, name)
            if row is None:
                return 0
            expires = self._expiration(seconds)
            if expires is not None and expires <= self._clock():
                self._delete(database, name)
            else:
                self._write(database, name, row['type'], row['value'], expires)
            return 1

    def persist(self, name):
        with self._connection(True) as database:
            row = self._read(database, name)
            if row is None or row['expiresAt'] is None:
                return 0
            if self.script_id and self._raw(database, name)[1] != 'null':
                self._replace_payload(database, name, row['type'], row['value'])
            self._write_metadata(database, name, row['type'], row['value'], None, persist=True)
            return 1

    def ttl(self, name):
        row = self.read_record(name)
        return -2 if row is None else -1 if row['expiresAt'] is None else max(0, math.ceil((row['expiresAt'] - self._clock()) / 1000))

    def rename(self, source, target):
        with self._connection(True) as database:
            row = self._read(database, source)
            if row is None:
                raise ScriptStorageError('ERR', f'Key does not exist: {_text(source)}')
            if _text(source) == _text(target):
                return 'OK'
            self._delete(database, target)
            self._write(database, target, row['type'], row['value'], row['expiresAt'])
            self._delete(database, source)
            return 'OK'

    def _names(self, database, include_expired=False):
        query = 'SELECT name FROM script_store_records WHERE script_id=?'
        arguments = (self.script_id,)
        if not include_expired:
            query += ' AND (expires_at IS NULL OR expires_at>?)'
            arguments += (self._clock(),)
        return [row[0] for row in database.execute(query + ' ORDER BY name', arguments)]

    def keys(self, pattern='*'):
        with self._connection() as database:
            expression = _glob(pattern)
            return [name for name in self._names(database) if expression.match(name)]

    def keys_with_prefix(self, prefix=''):
        with self._connection() as database:
            return [name for name in self._names(database) if name.startswith(_text(prefix))]

    keysWithPrefix = keys_with_prefix
    prefix = keys_with_prefix

    def scan(self, cursor=0, *options):
        parsed = _scan_options(options)
        return _scan(self.keys(parsed['match']), cursor, parsed['count'])

    def clear(self, prefix=''):
        with self._connection(True) as database:
            count = 0
            for name in self._names(database, True):
                if name.startswith(_text(prefix)):
                    count += int(self._read(database, name) is not None)
                    self._delete(database, name)
            return count

    def cleanup(self, name):
        with self._connection(True) as database:
            row = self._raw(database, name)
            return self._delete(database, name) if row and row[2] is not None and row[2] <= self._clock() else 0

    def _indexed_hash(self, database, name):
        """Select a live indexed hash without reconstructing its complete value."""
        raw = self._raw(database, name)
        if not self.script_id or not raw or raw[:2] != ('hash', 'null'):
            return None
        expires, revision = raw[2:]
        if not _safe_integer(revision, 1) or expires is not None and not _safe_integer(expires):
            raise ScriptStorageError('FAST_STORAGE_CORRUPT', f'Invalid hash metadata: {_text(name)}')
        if expires is not None and expires <= self._clock():
            return None
        return self._require_payload(database, name, 'hash'), expires

    def hget(self, name, field):
        with self._connection() as database:
            indexed = self._indexed_hash(database, name)
            if indexed:
                row = database.execute('SELECT value FROM store_hashes WHERE script_id=? AND name=? AND field=?',
                                       (*indexed[0], _text(field))).fetchone()
                return row[0] if row else None
            row = self._typed(database, name, 'hash')
            return row['value'].get(_text(field)) if row else None

    def hset(self, name, field, value):
        with self._connection(True) as database:
            indexed = self._indexed_hash(database, name)
            if indexed:
                location, expires = indexed
                args = (*location, _text(field))
                existed = database.execute('SELECT 1 FROM store_hashes WHERE script_id=? AND name=? AND field=?', args).fetchone()
                if existed:
                    database.execute('UPDATE store_hashes SET value=? WHERE script_id=? AND name=? AND field=?',
                                     (_text(value), *args))
                else:
                    database.execute('INSERT INTO store_hashes(script_id,name,field,value) VALUES(?,?,?,?)',
                                     (*args, _text(value)))
                self._write_metadata(database, name, 'hash', None, expires)
                return 0 if existed else 1
            row = self._typed(database, name, 'hash')
            values = row['value'] if row else {}
            field = _text(field)
            existed = field in values
            values[field] = _text(value)
            self._write(database, name, 'hash', values, row['expiresAt'] if row else None)
            return 0 if existed else 1

    def hdel(self, name, *fields):
        with self._connection(True) as database:
            indexed = self._indexed_hash(database, name)
            if indexed:
                location, expires = indexed
                count = sum(database.execute('DELETE FROM store_hashes WHERE script_id=? AND name=? AND field=?',
                                             (*location, _text(field))).rowcount for field in fields)
                if count:
                    if database.execute('SELECT 1 FROM store_hashes WHERE script_id=? AND name=? LIMIT 1', location).fetchone():
                        self._write_metadata(database, name, 'hash', None, expires)
                    else:
                        self._delete(database, name)
                return count
            row = self._typed(database, name, 'hash')
            if row is None:
                return 0
            count = 0
            for field in fields:
                if _text(field) in row['value']:
                    del row['value'][_text(field)]
                    count += 1
            if count:
                if row['value']:
                    self._write(database, name, 'hash', row['value'], row['expiresAt'])
                else:
                    self._delete(database, name)
            return count

    def hexists(self, name, field):
        return int(self.hget(name, field) is not None)

    def hgetall(self, name):
        with self._connection() as database:
            row = self._typed(database, name, 'hash')
            values = row['value'] if row else {}
            return {field: values[field] for field in sorted(values, key=_lexical)}

    def hlen(self, name):
        with self._connection() as database:
            indexed = self._indexed_hash(database, name)
            if indexed:
                return database.execute('SELECT count(*) FROM store_hashes WHERE script_id=? AND name=?',
                                        indexed[0]).fetchone()[0]
            return len(self.hgetall(name))

    def hscan(self, name, cursor=0, *options):
        parsed = _scan_options(options)
        expression = _glob(parsed['match'])
        with self._connection() as database:
            indexed = self._indexed_hash(database, name)
            if indexed:
                try:
                    start = max(0, int(float(cursor)))
                except (TypeError, ValueError, OverflowError):
                    start = 0
                rows = database.execute('SELECT field,value FROM store_hashes WHERE script_id=? AND name=? '
                                        'ORDER BY field', indexed[0])
                page, count = [], 0
                for field, value in rows:
                    if not expression.match(field):
                        continue
                    if count >= start + parsed['count']:
                        return [str(count), page]
                    if count >= start:
                        page.extend((field, value))
                    count += 1
                return ['0', page]
            values = self.hgetall(name)
        next_cursor, fields = _scan([field for field in values if expression.match(field)], cursor, parsed['count'])
        return [next_cursor, [item for field in fields for item in (field, values[field])]]

    def _list(self, database, name):
        row = self._typed(database, name, 'list')
        return row, row['value'] if row else []

    def _replace_list(self, database, name, values, expires=None):
        if values:
            self._write(database, name, 'list', values, expires)
        else:
            self._delete(database, name)

    def _push(self, name, values, left):
        with self._connection(True) as database:
            row, items = self._list(database, name)
            values = list(map(_text, values))
            if values:
                items = values[::-1] + items if left else items + values
                self._replace_list(database, name, items, row['expiresAt'] if row else None)
            return len(items)

    def lpush(self, name, *values):
        return self._push(name, values, True)

    def rpush(self, name, *values):
        return self._push(name, values, False)

    def rpop(self, name):
        with self._connection(True) as database:
            row, items = self._list(database, name)
            if not items:
                return None
            value = items.pop()
            self._replace_list(database, name, items, row['expiresAt'])
            return value

    def lrange(self, name, start, end):
        with self._connection() as database:
            return _range(self._list(database, name)[1], start, end)

    def llen(self, name):
        return len(self.lrange(name, 0, -1))

    def lindex(self, name, index):
        with self._connection() as database:
            items = self._list(database, name)[1]
            index = int(index)
            index = len(items) + index if index < 0 else index
            return items[index] if 0 <= index < len(items) else None

    def lset(self, name, index, value):
        with self._connection(True) as database:
            row, items = self._list(database, name)
            index = int(index)
            index = len(items) + index if index < 0 else index
            if not 0 <= index < len(items):
                raise ScriptStorageError('ERR', f'List index is out of range: {_text(name)}[{index}]')
            items[index] = _text(value)
            self._replace_list(database, name, items, row['expiresAt'])
            return 'OK'

    def lrem(self, name, count, value):
        with self._connection(True) as database:
            row, items = self._list(database, name)
            count, value = int(count), _text(value)
            source = items[::-1] if count < 0 else items
            limit, removed, kept = abs(count) if count else len(items), 0, []
            for item in source:
                if item == value and removed < limit:
                    removed += 1
                else:
                    kept.append(item)
            if removed:
                self._replace_list(database, name, kept[::-1] if count < 0 else kept, row['expiresAt'])
            return removed

    def sadd(self, name, *values):
        with self._connection(True) as database:
            row = self._typed(database, name, 'set')
            members = set(row['value']) if row else set()
            original = len(members)
            members.update(map(_text, values))
            if len(members) != original:
                self._write(database, name, 'set', sorted(members, key=_lexical), row['expiresAt'] if row else None)
            return len(members) - original

    def srem(self, name, *values):
        with self._connection(True) as database:
            row = self._typed(database, name, 'set')
            if row is None:
                return 0
            members = set(row['value'])
            original = len(members)
            members.difference_update(map(_text, values))
            count = original - len(members)
            if count:
                if members:
                    self._write(database, name, 'set', sorted(members, key=_lexical), row['expiresAt'])
                else:
                    self._delete(database, name)
            return count

    def smembers(self, name):
        with self._connection() as database:
            row = self._typed(database, name, 'set')
            return sorted(row['value'], key=_lexical) if row else []

    def sismember(self, name, value):
        return int(_text(value) in self.smembers(name))

    def scard(self, name):
        return len(self.smembers(name))

    def sscan(self, name, cursor=0, *options):
        parsed = _scan_options(options)
        expression = _glob(parsed['match'])
        return _scan([value for value in self.smembers(name) if expression.match(value)], cursor, parsed['count'])

    def zadd(self, name, *args):
        if len(args) % 2:
            raise ScriptStorageError('ERR', f'zadd parameter is invalid: {_text(name)}')
        with self._connection(True) as database:
            row = self._typed(database, name, 'zset')
            members = dict(row['value']) if row else {}
            original = len(members)
            for score, member in zip(args[::2], args[1::2]):
                try:
                    score = float(score)
                except (TypeError, ValueError, OverflowError) as error:
                    raise ScriptStorageError('ERR', f'zadd parameter is invalid: {_text(name)}') from error
                if not math.isfinite(score):
                    raise ScriptStorageError('ERR', f'zadd parameter is invalid: {_text(name)}')
                members[_text(member)] = score
            if args:
                values = sorted([[member, score] for member, score in members.items()], key=lambda item: (item[1], _lexical(item[0])))
                self._write(database, name, 'zset', values, row['expiresAt'] if row else None)
            return len(members) - original

    def zrem(self, name, *values):
        with self._connection(True) as database:
            row = self._typed(database, name, 'zset')
            if row is None:
                return 0
            members = dict(row['value'])
            original = len(members)
            for value in values:
                members.pop(_text(value), None)
            count = original - len(members)
            if count:
                if members:
                    self._write(database, name, 'zset', [[member, score] for member, score in members.items()], row['expiresAt'])
                else:
                    self._delete(database, name)
            return count

    def zscore(self, name, value):
        with self._connection() as database:
            row = self._typed(database, name, 'zset')
            score = dict(row['value']).get(_text(value)) if row else None
            return None if score is None else format(score, 'g')

    def zcard(self, name):
        with self._connection() as database:
            row = self._typed(database, name, 'zset')
            return len(row['value']) if row else 0

    def _sorted(self, name, reverse=False):
        with self._connection() as database:
            row = self._typed(database, name, 'zset')
            return sorted(row['value'], key=lambda item: (item[1], _lexical(item[0])), reverse=reverse) if row else []

    def _zrange(self, name, start, end, reverse, with_scores=False):
        rows = _range(self._sorted(name, reverse), start, end)
        return [item for member, score in rows for item in (member, format(score, 'g'))] if str(with_scores).lower() == 'withscores' else [member for member, _ in rows]

    def zrange(self, name, start, end, with_scores=False):
        return self._zrange(name, start, end, False, with_scores)

    def zrevrange(self, name, start, end, with_scores=False):
        return self._zrange(name, start, end, True, with_scores)

    def zscan(self, name, cursor=0, *options):
        parsed = _scan_options(options)
        expression = _glob(parsed['match'])
        next_cursor, rows = _scan([row for row in self._sorted(name) if expression.match(row[0])], cursor, parsed['count'])
        return [next_cursor, [item for member, score in rows for item in (member, format(score, 'g'))]]

    def compare_and_set(self, name, expected_revision, value, expire_seconds=_UNSET):
        if expected_revision is not None and not _safe_integer(expected_revision, 1):
            raise TypeError('expected_revision must be None or a positive safe integer')
        if not isinstance(value, str):
            raise TypeError('compare_and_set requires a string payload')
        with self._connection(True, require_commit=True) as database:
            row = self._read(database, name)
            if (row['revision'] if row else None) != expected_revision:
                raise ScriptStorageError('FAST_STORAGE_CONFLICT', f'Record revision changed: {_text(name)}')
            if row and row['type'] != 'string':
                raise ScriptStorageError('WRONGTYPE', f'Operation against a key holding the wrong kind of value: {_text(name)}')
            return self._write(database, name, 'string', value, self._expiration(expire_seconds, row['expiresAt'] if row else None))

    compareAndSet = compare_and_set

    def atomic_update_record(self, name, updater, expire_seconds=_UNSET):
        if not callable(updater):
            raise TypeError('updater must be a synchronous function')
        if inspect.iscoroutinefunction(updater):
            raise ScriptStorageError('FAST_STORAGE_ASYNC_UPDATE', 'updater must be synchronous')
        with self._connection(True, require_commit=True) as database:
            row = self._typed(database, name, 'string')
            value = updater(row['value'] if row else None)
            if inspect.isawaitable(value):
                if inspect.iscoroutine(value):
                    value.close()
                raise ScriptStorageError('FAST_STORAGE_ASYNC_UPDATE', 'updater must be synchronous')
            if value is None:
                self._delete(database, name)
                return None
            if not isinstance(value, str):
                raise TypeError('updater must return a string or None')
            return self._write(database, name, 'string', value, self._expiration(expire_seconds, row['expiresAt'] if row else None))

    def atomic_update(self, name, updater, expire_seconds=_UNSET):
        record = self.atomic_update_record(name, updater, expire_seconds)
        return record['value'] if record is not None else None

    atomicUpdate = atomic_update


_PUBLIC_METHODS = frozenset(('get', 'set', 'setex', 'incr', 'delete', 'remove', 'exists', 'type', 'expire', 'persist', 'ttl',
    'rename', 'keys', 'keys_with_prefix', 'keysWithPrefix', 'prefix', 'scan', 'clear', 'hget', 'hset', 'hdel', 'hexists', 'hlen',
    'hgetall', 'hscan', 'lpush', 'rpush', 'rpop', 'llen', 'lindex', 'lrange', 'lset', 'lrem', 'sadd', 'srem', 'smembers',
    'sismember', 'scard', 'sscan', 'zadd', 'zrem', 'zscore', 'zcard', 'zrange', 'zrevrange', 'zscan', 'atomic_update',
    'atomicUpdate', 'compare_and_set', 'compareAndSet', 'read_record', 'readRecord'))


class ScriptStorageProxy:
    """Resolve the caller's context at invocation time, including saved methods."""
    def __init__(self, database_path_provider, now=None):
        if not callable(database_path_provider):
            raise TypeError('A lazy existing database path provider is required')
        self._path_provider = database_path_provider
        self._now = now
        self._stores = {}
        self._lock = threading.RLock()

    def _store(self):
        return self.store_for_identity(resolve_script_identity())

    def store_for_identity(self, identity):
        scope = script_storage_scope(identity)
        path = self._path_provider()
        key = (path, scope)
        with self._lock:
            if key not in self._stores:
                self._stores[key] = ScriptDbStore(script_id=scope, database_path=path, now=self._now)
            return self._stores[key]

    def __getattr__(self, name):
        if name not in _PUBLIC_METHODS:
            raise AttributeError(name)
        def scoped_method(*args, **kwargs):
            return getattr(self._store(), name)(*args, **kwargs)
        return scoped_method
