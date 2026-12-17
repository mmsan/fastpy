import os
import sqlite3
import time


_TABLES = ('store_strings', 'store_hashes', 'store_lists', 'store_sets', 'store_sorted_sets')
_SCHEMA = '''
CREATE TABLE IF NOT EXISTS store_keys(name TEXT PRIMARY KEY,type TEXT NOT NULL,expires_at INTEGER);
CREATE TABLE IF NOT EXISTS store_strings(name TEXT PRIMARY KEY,value BLOB);
CREATE TABLE IF NOT EXISTS store_hashes(name TEXT NOT NULL,field TEXT NOT NULL,value TEXT,PRIMARY KEY(name,field));
CREATE TABLE IF NOT EXISTS store_lists(name TEXT NOT NULL,position INTEGER NOT NULL,value TEXT,PRIMARY KEY(name,position));
CREATE TABLE IF NOT EXISTS store_sets(name TEXT NOT NULL,value TEXT NOT NULL,PRIMARY KEY(name,value));
CREATE TABLE IF NOT EXISTS store_sorted_sets(name TEXT NOT NULL,value TEXT NOT NULL,score REAL NOT NULL,PRIMARY KEY(name,value));
'''


def database_path():
    """Return the configured or default shared database path."""
    path = os.environ.get('FAST_DB_PATH')
    if path:
        return path
    root = os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Local')
    return os.path.join(root, 'FastGoTo', 'FastGoTo.db')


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


"""
其以 Redis 风格操作本应用 SQLite 数据库
"""
class LocalDataStore:
    def _open(self):
        path = database_path()
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        database = sqlite3.connect(path, timeout=5)
        database.execute('PRAGMA busy_timeout=5000')
        database.executescript(_SCHEMA)
        return database

    @staticmethod
    def _now():
        return int(time.time() * 1000)

    def _remove_data(self, database, name):
        for table in _TABLES:
            database.execute(f'DELETE FROM {table} WHERE name=?', (name,))

    def _cleanup(self, database, name):
        row = database.execute('SELECT expires_at FROM store_keys WHERE name=?', (name,)).fetchone()
        if row and row[0] is not None and int(row[0]) <= self._now():
            self._remove_data(database, name)
            database.execute('DELETE FROM store_keys WHERE name=?', (name,))

    def _key_type(self, database, name):
        self._cleanup(database, name)
        row = database.execute('SELECT type FROM store_keys WHERE name=?', (name,)).fetchone()
        return row[0] if row else None

    def _assert_type(self, database, name, expected):
        actual = self._key_type(database, name)
        if actual and actual != expected:
            raise RuntimeError(f'WRONGTYPE Operation against a key holding the wrong kind of value: {name}')

    def _ensure_type(self, database, name, expected, overwrite=False):
        actual = self._key_type(database, name)
        if actual and actual != expected:
            if not overwrite:
                raise RuntimeError(f'WRONGTYPE Operation against a key holding the wrong kind of value: {name}')
            self._remove_data(database, name)
        database.execute(
            'INSERT INTO store_keys(name,type,expires_at) VALUES(?,?,NULL) '
            'ON CONFLICT(name) DO UPDATE SET type=excluded.type', (name, expected))

    def _remove_key_if_empty(self, database, name, table):
        if not database.execute(f'SELECT 1 FROM {table} WHERE name=? LIMIT 1', (name,)).fetchone():
            self._remove_data(database, name)
            database.execute('DELETE FROM store_keys WHERE name=?', (name,))

    def _set_expiration(self, database, name, seconds):
        if seconds:
            database.execute('UPDATE store_keys SET expires_at=? WHERE name=?',
                             (self._now() + int(float(seconds) * 1000), name))

    def _list(self, database, name):
        self._assert_type(database, name, 'list')
        return [str(row[0]) for row in database.execute(
            'SELECT value FROM store_lists WHERE name=? ORDER BY position', (name,))]

    def _replace_list(self, database, name, values):
        if not values:
            self._remove_data(database, name)
            database.execute('DELETE FROM store_keys WHERE name=?', (name,))
            return
        self._ensure_type(database, name, 'list')
        database.execute('DELETE FROM store_lists WHERE name=?', (name,))
        database.executemany('INSERT INTO store_lists(name,position,value) VALUES(?,?,?)',
                             ((name, index, _text(value)) for index, value in enumerate(values)))

    @staticmethod
    def _glob(pattern):
        import re
        return re.compile('^' + re.escape(str(pattern)).replace(r'\*', '.*') + '$')

    @staticmethod
    def _scan_options(options):
        result = {'count': 10, 'match': None}
        for index in range(0, len(options), 2):
            option = str(options[index]).lower()
            if index + 1 >= len(options):
                continue
            if option == 'count':
                try:
                    result['count'] = max(1, int(options[index + 1]))
                except (TypeError, ValueError):
                    result['count'] = 10
            elif option == 'match':
                result['match'] = options[index + 1]
        return result

    def get(self, name):
        with self._open() as database:
            self._assert_type(database, name, 'string')
            row = database.execute('SELECT value FROM store_strings WHERE name=?', (name,)).fetchone()
            if not row:
                return None
            return row[0].decode('utf-8') if isinstance(row[0], bytes) else str(row[0])

    def set(self, name, value, expire_seconds=None):
        with self._open() as database:
            self._ensure_type(database, name, 'string', True)
            database.execute('DELETE FROM store_strings WHERE name=?', (name,))
            database.execute('INSERT INTO store_strings(name,value) VALUES(?,?)', (name, _text(value)))
            self._set_expiration(database, name, expire_seconds)
            return 'OK'

    def setex(self, name, seconds, value):
        return self.set(name, value, seconds)

    def incr(self, name):
        current = self.get(name)
        try:
            value = 1 if current is None else float(current) + 1
        except ValueError as error:
            raise RuntimeError(f'值不是整数: {name}') from error
        if isinstance(value, float) and not value.is_integer():
            raise RuntimeError(f'值不是整数: {name}')
        value = int(value)
        self.set(name, value)
        return value

    def delete(self, *names):
        with self._open() as database:
            count = 0
            for name in names:
                self._cleanup(database, name)
                if database.execute('SELECT 1 FROM store_keys WHERE name=?', (name,)).fetchone():
                    count += 1
                self._remove_data(database, name)
                database.execute('DELETE FROM store_keys WHERE name=?', (name,))
            return count

    remove = delete

    def exists(self, name):
        with self._open() as database:
            self._cleanup(database, name)
            return int(bool(database.execute('SELECT 1 FROM store_keys WHERE name=?', (name,)).fetchone()))

    def type(self, name):
        with self._open() as database:
            return self._key_type(database, name) or 'none'

    def expire(self, name, seconds):
        with self._open() as database:
            self._cleanup(database, name)
            if not database.execute('SELECT 1 FROM store_keys WHERE name=?', (name,)).fetchone():
                return 0
            self._set_expiration(database, name, seconds)
            return 1

    def persist(self, name):
        with self._open() as database:
            self._cleanup(database, name)
            result = database.execute('UPDATE store_keys SET expires_at=NULL WHERE name=? AND expires_at IS NOT NULL', (name,))
            return result.rowcount

    def ttl(self, name):
        with self._open() as database:
            self._cleanup(database, name)
            row = database.execute('SELECT expires_at FROM store_keys WHERE name=?', (name,)).fetchone()
            if not row:
                return -2
            if row[0] is None:
                return -1
            return max(0, int((int(row[0]) - self._now() + 999) / 1000))

    def rename(self, source, target):
        with self._open() as database:
            self._cleanup(database, source)
            if not database.execute('SELECT 1 FROM store_keys WHERE name=?', (source,)).fetchone():
                raise RuntimeError(f'不存在的键: {source}')
            self._remove_data(database, target)
            database.execute('DELETE FROM store_keys WHERE name=?', (target,))
            for table in _TABLES:
                database.execute(f'UPDATE {table} SET name=? WHERE name=?', (target, source))
            database.execute('UPDATE store_keys SET name=? WHERE name=?', (target, source))
            return 'OK'

    def keys(self, pattern='*'):
        with self._open() as database:
            scoped = any(row[1] == 'script_id' for row in database.execute('PRAGMA table_info(store_keys)'))
            where = 'WHERE script_id IS NULL ' if scoped else ''
            names = [row[0] for row in database.execute('SELECT name FROM store_keys ' + where + 'ORDER BY name')]
            regex = self._glob(pattern)
            return [name for name in names if not self._cleanup(database, name) and self._key_type(database, name) and regex.match(name)]

    def hget(self, name, field):
        with self._open() as database:
            self._assert_type(database, name, 'hash')
            row = database.execute('SELECT value FROM store_hashes WHERE name=? AND field=?', (name, field)).fetchone()
            return None if not row else (None if row[0] is None else str(row[0]))

    def hset(self, name, field, value):
        with self._open() as database:
            self._ensure_type(database, name, 'hash')
            exists = database.execute('SELECT 1 FROM store_hashes WHERE name=? AND field=?', (name, field)).fetchone()
            database.execute('INSERT INTO store_hashes(name,field,value) VALUES(?,?,?) '
                             'ON CONFLICT(name,field) DO UPDATE SET value=excluded.value',
                             (name, field, _text(value)))
            return 0 if exists else 1

    def hdel(self, name, *fields):
        with self._open() as database:
            self._assert_type(database, name, 'hash')
            count = sum(database.execute('DELETE FROM store_hashes WHERE name=? AND field=?', (name, field)).rowcount for field in fields)
            self._remove_key_if_empty(database, name, 'store_hashes')
            return count

    def hexists(self, name, field):
        with self._open() as database:
            self._assert_type(database, name, 'hash')
            return int(bool(database.execute('SELECT 1 FROM store_hashes WHERE name=? AND field=?', (name, field)).fetchone()))

    def hlen(self, name):
        with self._open() as database:
            self._assert_type(database, name, 'hash')
            return database.execute('SELECT COUNT(*) FROM store_hashes WHERE name=?', (name,)).fetchone()[0]

    def hgetall(self, name):
        with self._open() as database:
            self._assert_type(database, name, 'hash')
            return {row[0]: None if row[1] is None else str(row[1]) for row in database.execute(
                'SELECT field,value FROM store_hashes WHERE name=? ORDER BY field', (name,))}

    def hscan(self, name, cursor=0, *options):
        values = list(self.hgetall(name).items())
        parsed = self._scan_options(options)
        if parsed['match'] is not None:
            regex = self._glob(parsed['match'])
            values = [item for item in values if regex.match(item[0])]
        start = int(cursor) or 0
        page = values[start:start + parsed['count']]
        return ['0' if start + len(page) >= len(values) else str(start + len(page)), [value for item in page for value in item]]

    def lpush(self, name, *values):
        with self._open() as database:
            items = self._list(database, name)
            self._replace_list(database, name, list(map(_text, values))[::-1] + items)
            return len(items) + len(values)

    def rpush(self, name, *values):
        with self._open() as database:
            items = self._list(database, name)
            self._replace_list(database, name, items + list(map(_text, values)))
            return len(items) + len(values)

    def rpop(self, name):
        with self._open() as database:
            items = self._list(database, name)
            if not items:
                return None
            value = items.pop()
            self._replace_list(database, name, items)
            return value

    def llen(self, name):
        with self._open() as database:
            return len(self._list(database, name))

    def lindex(self, name, index):
        with self._open() as database:
            items = self._list(database, name)
            index = int(index)
            index = len(items) + index if index < 0 else index
            return items[index] if 0 <= index < len(items) else None

    def lrange(self, name, start, end):
        with self._open() as database:
            items = self._list(database, name)
            start, end = int(start), int(end)
            start = max(0, len(items) + start if start < 0 else start)
            end = len(items) + end if end < 0 else end
            return [] if end < start else items[start:end + 1]

    def lset(self, name, index, value):
        with self._open() as database:
            items = self._list(database, name)
            index = int(index)
            index = len(items) + index if index < 0 else index
            if not 0 <= index < len(items):
                raise RuntimeError(f'列表索引超出范围: {name}[{index}]')
            items[index] = _text(value)
            self._replace_list(database, name, items)
            return 'OK'

    def lrem(self, name, count, value):
        with self._open() as database:
            items, count, value = self._list(database, name), int(count), _text(value)
            source, limit = (list(reversed(items)), abs(count)) if count < 0 else (items, count or len(items))
            kept, removed = [], 0
            for item in source:
                if item == value and removed < limit:
                    removed += 1
                else:
                    kept.append(item)
            self._replace_list(database, name, list(reversed(kept)) if count < 0 else kept)
            return removed

    def sadd(self, name, *values):
        with self._open() as database:
            self._ensure_type(database, name, 'set')
            count = 0
            for value in values:
                count += database.execute('INSERT OR IGNORE INTO store_sets(name,value) VALUES(?,?)', (name, _text(value))).rowcount
            return count

    def srem(self, name, *values):
        with self._open() as database:
            self._assert_type(database, name, 'set')
            count = sum(database.execute('DELETE FROM store_sets WHERE name=? AND value=?', (name, _text(value))).rowcount for value in values)
            self._remove_key_if_empty(database, name, 'store_sets')
            return count

    def smembers(self, name):
        with self._open() as database:
            self._assert_type(database, name, 'set')
            return [row[0] for row in database.execute('SELECT value FROM store_sets WHERE name=? ORDER BY value', (name,))]

    def sismember(self, name, value):
        with self._open() as database:
            self._assert_type(database, name, 'set')
            return int(bool(database.execute('SELECT 1 FROM store_sets WHERE name=? AND value=?', (name, _text(value))).fetchone()))

    def scard(self, name):
        with self._open() as database:
            self._assert_type(database, name, 'set')
            return database.execute('SELECT COUNT(*) FROM store_sets WHERE name=?', (name,)).fetchone()[0]

    def sscan(self, name, cursor=0, *options):
        values = self.smembers(name)
        parsed = self._scan_options(options)
        if parsed['match'] is not None:
            values = [value for value in values if self._glob(parsed['match']).match(value)]
        start = int(cursor) or 0
        page = values[start:start + parsed['count']]
        return ['0' if start + len(page) >= len(values) else str(start + len(page)), page]

    def zadd(self, name, *args):
        if len(args) % 2:
            raise RuntimeError(f'zadd 参数无效: {name}')
        with self._open() as database:
            self._ensure_type(database, name, 'zset')
            count = 0
            for score, value in zip(args[::2], args[1::2]):
                try:
                    score = float(score)
                except (TypeError, ValueError) as error:
                    raise RuntimeError(f'zadd 参数无效: {name}') from error
                if score == float('inf') or score == float('-inf') or score != score:
                    raise RuntimeError(f'zadd 参数无效: {name}')
                value = _text(value)
                exists = database.execute('SELECT 1 FROM store_sorted_sets WHERE name=? AND value=?', (name, value)).fetchone()
                database.execute('INSERT INTO store_sorted_sets(name,value,score) VALUES(?,?,?) '
                                 'ON CONFLICT(name,value) DO UPDATE SET score=excluded.score', (name, value, score))
                count += 0 if exists else 1
            return count

    def zrem(self, name, *values):
        with self._open() as database:
            self._assert_type(database, name, 'zset')
            count = sum(database.execute('DELETE FROM store_sorted_sets WHERE name=? AND value=?', (name, _text(value))).rowcount for value in values)
            self._remove_key_if_empty(database, name, 'store_sorted_sets')
            return count

    def zscore(self, name, value):
        with self._open() as database:
            self._assert_type(database, name, 'zset')
            row = database.execute('SELECT score FROM store_sorted_sets WHERE name=? AND value=?', (name, _text(value))).fetchone()
            return None if not row else format(row[0], 'g')

    def zcard(self, name):
        with self._open() as database:
            self._assert_type(database, name, 'zset')
            return database.execute('SELECT COUNT(*) FROM store_sorted_sets WHERE name=?', (name,)).fetchone()[0]

    def _zrange(self, name, start, end, reverse, with_scores=False):
        with self._open() as database:
            self._assert_type(database, name, 'zset')
            order = 'DESC' if reverse else 'ASC'
            rows = list(database.execute(f'SELECT value,score FROM store_sorted_sets WHERE name=? ORDER BY score {order},value {order}', (name,)))
            start, end = int(start), int(end)
            start = max(0, len(rows) + start if start < 0 else start)
            end = len(rows) + end if end < 0 else end
            page = [] if end < start else rows[start:end + 1]
            return [value for row in page for value in (row[0], format(row[1], 'g'))] if str(with_scores).lower() == 'withscores' else [row[0] for row in page]

    def zrange(self, name, start, end, with_scores=False):
        return self._zrange(name, start, end, False, with_scores)

    def zrevrange(self, name, start, end, with_scores=False):
        return self._zrange(name, start, end, True, with_scores)

    def zscan(self, name, cursor=0, *options):
        with self._open() as database:
            self._assert_type(database, name, 'zset')
            parsed = self._scan_options(options)
            rows = list(database.execute('SELECT value,score FROM store_sorted_sets WHERE name=? ORDER BY score,value', (name,)))
            if parsed['match'] is not None:
                rows = [row for row in rows if self._glob(parsed['match']).match(row[0])]
            start = int(cursor) or 0
            page = rows[start:start + parsed['count']]
            return ['0' if start + len(page) >= len(rows) else str(start + len(page)),
                    [value for row in page for value in (row[0], format(row[1], 'g'))]]


db = LocalDataStore()

get = db.get
set = db.set
setex = db.setex
incr = db.incr
delete = db.delete
remove = db.remove
exists = db.exists
type = db.type
expire = db.expire
persist = db.persist
ttl = db.ttl
rename = db.rename
keys = db.keys
hget = db.hget
hset = db.hset
hdel = db.hdel
hexists = db.hexists
hlen = db.hlen
hgetall = db.hgetall
hscan = db.hscan
lpush = db.lpush
rpush = db.rpush
rpop = db.rpop
llen = db.llen
lindex = db.lindex
lrange = db.lrange
lset = db.lset
lrem = db.lrem
sadd = db.sadd
srem = db.srem
smembers = db.smembers
sismember = db.sismember
scard = db.scard
sscan = db.sscan
zadd = db.zadd
zrem = db.zrem
zscore = db.zscore
zcard = db.zcard
zrange = db.zrange
zrevrange = db.zrevrange
zscan = db.zscan

