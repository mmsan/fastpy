"""Synthetic only: tempfile SQLite, controlled FAST_DB_PATH, no runtime launch.

Run: PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s test -p test_script_storage.py -v
The cross-language test uses Node 24's built-in SQLite and the actual JS store.
"""
import asyncio
from contextlib import closing
import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils.script_identity import (
    base62_script_id, bind_script_callback, canonical_script_id, capture_script_context,
    current_script_identity, resolve_script_identity, run_with_project_identity,
    run_with_script_context, run_with_script_identity, script_identity_display_id,
    set_script_identity_resolver,
)
from utils.script_db_store import MAX_SAFE_INTEGER, ScriptDbStore, ScriptStorageError, ScriptStorageProxy
from utils.script_period_data import ScriptPeriodDataStore, local_period_bucket
from zoneinfo import ZoneInfo

A_ID = '11111111-1111-4111-8111-111111111111'
B_ID = '22222222-2222-4222-8222-222222222222'
A = dict(kind='script', scriptId=A_ID, entryFile='/synthetic/cmd/a.py', language='python')
B = dict(kind='script', scriptId=B_ID, entryFile='/synthetic/cmd/b.py', language='python')


class IdentityTests(unittest.TestCase):
    def tearDown(self):
        set_script_identity_resolver(None)

    def test_base62_uuid_spelling_identity_and_display(self):
        source = base62_script_id(A_ID)
        self.assertEqual(len(source), 22)
        self.assertEqual(canonical_script_id(source), A_ID)
        self.assertEqual(canonical_script_id(A_ID.upper()), A_ID)
        self.assertEqual(canonical_script_id(A_ID.replace('-', '')), A_ID)
        self.assertIsNone(canonical_script_id('0' * 22))
        self.assertIsNone(canonical_script_id('z' * 22))
        def check():
            self.assertEqual(current_script_identity()['scriptId'], A_ID)
            self.assertEqual(script_identity_display_id(), source)
            with self.assertRaises(TypeError):
                current_script_identity()['scriptId'] = B_ID
        run_with_script_identity({**A, 'scriptId': source}, check)
        self.assertIsNone(current_script_identity())

    def test_managed_nested_and_ordinary_helper_context(self):
        seen = []
        def utility():
            seen.append(current_script_identity()['scriptId'])
        def entry():
            utility()
            run_with_script_identity(B, utility)
            utility()
        run_with_script_identity(A, entry)
        self.assertEqual(seen, [A_ID, B_ID, A_ID])
        with self.assertRaisesRegex(RuntimeError, 'FAST_SCRIPT_IDENTITY_INVALID'):
            run_with_script_identity({**A, 'sourceId': base62_script_id(B_ID)}, utility)

    def test_callbacks_capture_known_and_unknown_context(self):
        known = run_with_script_identity(A, lambda: bind_script_callback(current_script_identity))
        unknown = bind_script_callback(current_script_identity)
        self.assertEqual(run_with_script_identity(B, known)['scriptId'], A_ID)
        self.assertIsNone(run_with_script_identity(B, unknown))
        self.assertIsNone(run_with_script_identity(A, lambda: run_with_script_context(None, current_script_identity)))
        seen = []
        thread = threading.Thread(target=bind_script_callback(lambda: seen.append(current_script_identity())))
        thread.start(); thread.join()
        self.assertEqual(seen, [None])

    def test_async_context_isolation_and_restore(self):
        async def check(identity):
            async def run():
                await asyncio.sleep(0)
                self.assertEqual(current_script_identity()['scriptId'], identity['scriptId'])
                return current_script_identity()['scriptId']
            return await run_with_script_identity(identity, run)
        async def main():
            self.assertEqual(await asyncio.gather(check(A), check(B)), [A_ID, B_ID])
            self.assertIsNone(current_script_identity())
        asyncio.run(main())

    def test_missing_writer_and_verified_receipt(self):
        missing = {**A, 'scriptId': None}
        with self.assertRaisesRegex(RuntimeError, 'FAST_SCRIPT_IDENTITY_WRITE_UNAVAILABLE'):
            run_with_script_identity(missing, resolve_script_identity)
        set_script_identity_resolver(lambda _: {'scriptId': A_ID})
        with self.assertRaisesRegex(RuntimeError, 'FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED'):
            run_with_script_identity(missing, resolve_script_identity)
        source = base62_script_id(A_ID)
        set_script_identity_resolver(lambda _: {'committed': True, 'id': source})
        def run():
            captured = capture_script_context()
            self.assertEqual(resolve_script_identity()['scriptId'], A_ID)
            self.assertEqual(captured.identity['sourceId'], source)
        run_with_script_identity(missing, run)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='fast-script-store-test-')
        self.path = str(Path(self.directory.name) / 'synthetic.sqlite')
        self.clock = [1700000000000]
        self.a = ScriptDbStore(database_path=self.path, script_id=A_ID, now=lambda: self.clock[0])
        self.b = ScriptDbStore(database_path=self.path, script_id=B_ID, now=lambda: self.clock[0])
        self.env = patch.dict(os.environ, {'FAST_DB_PATH': self.path})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        set_script_identity_resolver(None)
        self.directory.cleanup()

    def test_core_factory_canonicalizes_existing_id_and_rejects_invalid_scope(self):
        self.a.set('shared', 'same')
        for spelling in (A_ID.upper(), A_ID.replace('-', ''), base62_script_id(A_ID)):
            store = ScriptDbStore(database_path=self.path, script_id=spelling)
            self.assertEqual(store.script_id, A_ID)
            self.assertEqual(store.get('shared'), 'same')
        with self.assertRaises(AttributeError):
            self.a.script_id = B_ID
        project = ScriptDbStore(database_path=self.path, script_id='')
        self.assertIsNone(project.get('shared'))
        for spelling in ('not-an-id', '0' * 22, '0' * 32, 'z' * 22, None):
            with self.assertRaises(TypeError):
                ScriptDbStore(database_path=self.path, script_id=spelling)

    def test_string_scope_and_legacy_table_untouched(self):
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute('CREATE TABLE store_strings(name TEXT PRIMARY KEY,value BLOB)')
            database.execute('INSERT INTO store_strings VALUES(?,?)', ('x', 'legacy'))
        self.assertEqual(self.a.set('x', 'A'), 'OK')
        self.assertEqual(self.b.set('x', 'B'), 'OK')
        self.assertEqual(self.a.get('x'), 'A')
        self.assertEqual(self.b.get('x'), 'B')
        self.assertEqual(self.a.delete('x'), 1)
        self.assertEqual(self.b.get('x'), 'B')
        with closing(sqlite3.connect(self.path)) as database, database:
            self.assertEqual(database.execute('SELECT value FROM store_strings').fetchone()[0], 'legacy')
            self.assertEqual(database.execute('SELECT DISTINCT script_id FROM script_store_records').fetchall(), [(B_ID,)])

    def test_hash_list_set_sorted_set_methods_and_shapes(self):
        self.assertEqual(self.a.hset('h', 'field', 1), 1)
        self.assertEqual(self.a.hset('h', 'field', 'again'), 0)
        self.assertEqual(self.a.hget('h', 'field'), 'again')
        self.assertEqual(self.a.hexists('h', 'field'), 1)
        self.assertEqual(self.a.hlen('h'), 1)
        self.assertEqual(self.a.hgetall('h'), {'field': 'again'})
        self.assertEqual(self.a.hscan('h', 0, 'MATCH', 'f*'), ['0', ['field', 'again']])
        self.assertEqual(self.a.hdel('h', 'field', 'field'), 1)
        self.assertEqual(self.a.type('h'), 'none')
        self.assertEqual(self.a.lpush('l', 'a', 'b'), 2)
        self.assertEqual(self.a.rpush('l', 'c', 'a'), 4)
        self.assertEqual(self.a.llen('l'), 4)
        self.assertEqual(self.a.lindex('l', -1), 'a')
        self.assertEqual(self.a.lrange('l', 0, -1), ['b', 'a', 'c', 'a'])
        self.assertEqual(self.a.lset('l', 0, 'z'), 'OK')
        self.assertEqual(self.a.lrem('l', -1, 'a'), 1)
        self.assertEqual(self.a.rpop('l'), 'c')
        self.assertEqual(self.a.sadd('s', 'a', 'b', 'a'), 2)
        self.assertEqual(self.a.smembers('s'), ['a', 'b'])
        self.assertEqual(self.a.sismember('s', 'a'), 1)
        self.assertEqual(self.a.scard('s'), 2)
        self.assertEqual(self.a.sscan('s', 0, 'COUNT', 1), ['1', ['a']])
        self.assertEqual(self.a.srem('s', 'a', 'a'), 1)
        self.assertEqual(self.a.zadd('z', 2, 'b', 1, 'a'), 2)
        self.assertEqual(self.a.zadd('z', 3, 'b'), 0)
        self.assertEqual(self.a.zscore('z', 'b'), '3')
        self.assertEqual(self.a.zcard('z'), 2)
        self.assertEqual(self.a.zrange('z', 0, -1, 'withscores'), ['a', '1', 'b', '3'])
        self.assertEqual(self.a.zrevrange('z', 0, -1), ['b', 'a'])
        self.assertEqual(self.a.zscan('z', 0), ['0', ['a', '1', 'b', '3']])
        self.assertEqual(self.a.zrem('z', 'a', 'a'), 1)
        for name in ('l', 's', 'z'):
            self.assertEqual(self.b.exists(name), 0)
        with self.assertRaisesRegex(ScriptStorageError, 'WRONGTYPE'):
            self.a.get('z')

    def test_scan_glob_literal_prefix_clear_and_rename_are_scoped(self):
        for name in ('a', 'b', 'star*', 'percent%_', 'percent%_tail', 'trail\n'):
            self.a.set(name, name)
            self.b.set(name, 'B')
        self.assertEqual(self.a.keys('[ab]'), ['a', 'b'])
        self.assertEqual(self.a.keys(r'star\*'), ['star*'])
        self.assertEqual(self.a.keys('trail'), [])
        self.assertEqual(self.a.prefix('percent%_'), ['percent%_', 'percent%_tail'])
        self.assertEqual(self.a.scan(0, 'MATCH', '[ab]', 'COUNT', 1), ['1', ['a']])
        self.assertEqual(self.a.clear('percent%_'), 2)
        self.assertEqual(self.a.rename('a', 'b'), 'OK')
        self.assertEqual(self.a.get('b'), 'a')
        self.assertEqual(self.a.rename('b', 'b'), 'OK')
        self.assertEqual(self.b.get('b'), 'B')
        self.assertEqual(self.a.clear('star*'), 1)
        self.assertEqual(self.a.keys(), ['b', 'trail\n'])
        self.assertEqual(len(self.b.keys()), 6)

    def test_expiry_observational_read_and_monotonic_revision(self):
        self.a.setex('x', 2, 'old')
        first = self.a.read_record('x')['revision']
        self.assertEqual(self.a.ttl('x'), 2)
        self.clock[0] += 2000
        self.assertIsNone(self.a.get('x'))
        self.assertEqual(self.a.exists('x'), 0)
        self.assertEqual(self.a.type('x'), 'none')
        self.assertEqual(self.a.keys(), [])
        self.assertEqual(self.a.ttl('x'), -2)
        with closing(sqlite3.connect(self.path)) as database, database:
            self.assertEqual(database.execute('SELECT revision FROM script_store_records').fetchone()[0], first)
        self.assertEqual(self.a.delete('x'), 0)
        self.a.set('x', 'new')
        self.assertGreater(self.a.read_record('x')['revision'], first)
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_CONFLICT'):
            self.a.compare_and_set('x', first, 'stale')
        self.a.setex('gone', 1, 'expired')
        self.clock[0] += 1000
        self.assertEqual(self.a.clear('gone'), 0)
        with closing(sqlite3.connect(self.path)) as database, database:
            self.assertEqual(database.execute('SELECT count(*) FROM script_store_records WHERE name="gone"').fetchone()[0], 0)
            self.assertEqual(database.execute('SELECT revision FROM script_store_revisions WHERE name="gone"').fetchone()[0], 2)

    def test_mutations_preserve_ttl_and_expiry_validation(self):
        self.a.setex('n', 5, '1')
        self.assertEqual(self.a.incr('n'), 2)
        self.assertEqual(self.a.ttl('n'), 5)
        self.assertEqual(self.a.persist('n'), 1)
        self.assertEqual(self.a.persist('n'), 0)
        self.assertEqual(self.a.ttl('n'), -1)
        self.assertEqual(self.a.expire('n', 0), 1)
        self.assertEqual(self.a.exists('n'), 0)
        for bad in (float('nan'), float('inf'), 'invalid', 0.0001):
            with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_INVALID_EXPIRY'):
                self.a.setex('bad', bad, 'no')
        self.assertEqual(self.a.exists('bad'), 0)

    def test_each_family_mutation_preserves_expiry_and_replacement_clears_it(self):
        for name, create, mutate in (
            ('h', lambda: self.a.hset('h', 'a', '1'), lambda: self.a.hset('h', 'b', '2')),
            ('l', lambda: self.a.rpush('l', '1'), lambda: self.a.rpush('l', '2')),
            ('s', lambda: self.a.sadd('s', '1'), lambda: self.a.sadd('s', '2')),
            ('z', lambda: self.a.zadd('z', 1, 'a'), lambda: self.a.zadd('z', 2, 'b')),
        ):
            create()
            self.a.expire(name, 5)
            mutate()
            self.assertEqual(self.a.ttl(name), 5)
        self.a.set('h', 'replacement')
        self.assertEqual(self.a.type('h'), 'string')
        self.assertEqual(self.a.ttl('h'), -1)
        self.a.rename('l', 'moved')
        self.assertEqual(self.a.type('moved'), 'list')
        self.assertEqual(self.a.ttl('moved'), 5)
        before = self.a.read_record('z')
        with self.assertRaisesRegex(ScriptStorageError, 'zadd parameter'):
            self.a.zadd('z', 3, 'valid', 'invalid', 'must-rollback')
        self.assertEqual(self.a.read_record('z'), before)

    def test_compare_and_set_atomic_update_and_nested_rollback(self):
        record = self.a.compare_and_set('x', None, 'one')
        self.assertEqual(self.a.compare_and_set('x', record['revision'], 'two')['revision'], 2)
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_CONFLICT'):
            self.a.compare_and_set('x', record['revision'], 'stale')
        def fail(value):
            self.a.set('nested', 'must rollback')
            self.a.hset('hash', 'field', 'must rollback')
            raise ValueError('stop')
        with self.assertRaisesRegex(ValueError, 'stop'):
            self.a.atomic_update('x', fail)
        self.assertEqual(self.a.get('x'), 'two')
        self.assertIsNone(self.a.get('nested'))
        self.assertEqual(self.a.hgetall('hash'), {})
        def bad(value):
            self.a.set('nested', 'must rollback')
            return {}
        with self.assertRaises(TypeError):
            self.a.atomic_update('x', bad)
        self.assertIsNone(self.a.get('nested'))
        async def asynchronous(value):
            return 'no'
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_ASYNC_UPDATE'):
            self.a.atomic_update('x', asynchronous)
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_ASYNC_UPDATE'):
            self.a.atomic_update('x', lambda value: asynchronous(value))
        self.assertEqual(self.a.atomic_update('x', lambda value: value + '!'), 'two!')
        self.assertIsNone(self.a.atomic_update('x', lambda value: None))

    def test_independent_connections_conflict_and_concurrent_increment(self):
        other = ScriptDbStore(database_path=self.path, script_id=A_ID, now=lambda: self.clock[0])
        self.a.set('n', 0)
        record = self.a.read_record('n')
        other.incr('n')
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_CONFLICT'):
            self.a.compare_and_set('n', record['revision'], 'lost')
        errors = []
        def worker(store):
            try:
                for _ in range(20):
                    store.incr('n')
            except BaseException as error:
                errors.append(error)
        threads = [threading.Thread(target=worker, args=(store,)) for store in (self.a, other)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(self.a.get('n'), '41')

    def test_revision_overflow_and_invalid_payload_fail_without_change(self):
        self.a.set('x', 'value')
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute('UPDATE script_store_revisions SET revision=?', (MAX_SAFE_INTEGER,))
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_REVISION_OVERFLOW'):
            self.a.set('x', 'no')
        self.assertEqual(self.a.get('x'), 'value')
        with closing(sqlite3.connect(self.path)) as database, database:
            database.execute('UPDATE script_store_records SET value=?', ('[]',))
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_CORRUPT'):
            self.a.get('x')

    def test_lazy_proxy_resolves_saved_methods_and_project_scope(self):
        calls = []
        proxy = ScriptStorageProxy(lambda: calls.append(True) or self.path, now=lambda: self.clock[0])
        saved_get = proxy.get
        with self.assertRaisesRegex(RuntimeError, 'FAST_SCRIPT_IDENTITY_UNKNOWN'):
            saved_get('x')
        with self.assertRaisesRegex(RuntimeError, 'FAST_SCRIPT_IDENTITY_WRITE_UNAVAILABLE'):
            run_with_script_identity({**A, 'scriptId': None}, saved_get, 'x')
        self.assertEqual(calls, [])
        run_with_script_identity(A, proxy.set, 'x', 'A')
        run_with_script_identity(B, proxy.set, 'x', 'B')
        self.assertEqual(run_with_script_identity(A, saved_get, 'x'), 'A')
        self.assertEqual(run_with_script_identity(B, saved_get, 'x'), 'B')
        run_with_project_identity(dict(entryFile='/synthetic/init.py', language='python'), proxy.set, 'x', 'project')
        self.assertEqual(run_with_script_identity(A, saved_get, 'x'), 'A')
        with closing(sqlite3.connect(self.path)) as database, database:
            self.assertEqual({row[0] for row in database.execute('SELECT script_id FROM script_store_records')}, {'', A_ID, B_ID})

    def test_actual_f_db_entry_with_synthetic_config_and_stubbed_transport(self):
        source_root = str(Path(__file__).resolve().parents[1])
        program = r'''
import builtins, io, os, sys, types
from pathlib import Path
sys.path.insert(0, os.environ['SYNTHETIC_SOURCE_ROOT'])
assert os.environ['FAST_DB_PATH'].startswith(os.environ['SYNTHETIC_TEST_ROOT'] + os.sep)
pydash = types.ModuleType('pydash')
pydash.size = len
sys.modules['pydash'] = pydash
transport = types.ModuleType('utils.message_bus')
sent = []
transport.message_bus = types.SimpleNamespace(publish=lambda *args: sent.append(args) or 1)
sys.modules['utils.message_bus'] = transport
original_open = builtins.open
config_path = str(Path(os.environ['SYNTHETIC_SOURCE_ROOT']) / 'config.yml')
def synthetic_open(file, *args, **kwargs):
    return io.StringIO('{}') if str(file) == config_path else original_open(file, *args, **kwargs)
builtins.open = synthetic_open
import f
from utils.script_identity import run_with_script_identity
A = dict(kind='script', scriptId='11111111-1111-4111-8111-111111111111', entryFile='/synthetic/a.py', language='python')
B = {**A, 'scriptId':'22222222-2222-4222-8222-222222222222', 'entryFile':'/synthetic/b.py'}
run_with_script_identity(A, f.db.set, 'same', 'A')
run_with_script_identity(B, f.db.set, 'same', 'B')
assert run_with_script_identity(A, f.db.get, 'same') == 'A'
assert run_with_script_identity(B, f.db.get, 'same') == 'B'
assert f.db.publish('synthetic', 'transport') == 1
assert sent[-1] == ('synthetic', 'transport')
def period_checks():
    today = f.dataToday
    today['count'] = 1
    today['nested'] = {'values': [2, 1]}
    today['nested']['values'].sort()
    assert f.dataToday is today
    assert f.flushData(today)['pending'] is False
    assert f.dataSaveState(today)['revision'] == 1
    f.atomicDataUpdate(today, lambda document: document.update(count=document['count'] + 1))
    assert today['count'] == 2
    week = f.dataWeek
    week['week'] = True
    assert f.flushData(week)['pending'] is False
    assert f.dataSaveState(week)['period'] == 'week'
run_with_script_identity(A, period_checks)
print('actual f.db synthetic integration passed')
'''
        env = {**os.environ, 'FAST_DB_PATH': self.path, 'SYNTHETIC_SOURCE_ROOT': source_root,
               'SYNTHETIC_TEST_ROOT': self.directory.name, 'PYTHONDONTWRITEBYTECODE': '1'}
        result = subprocess.run([sys.executable, '-c', program], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('actual f.db synthetic integration passed', result.stdout)

    @unittest.skipUnless(shutil.which('node'), 'Node is required for actual shared-SQLite verification')
    def test_actual_python_javascript_share_schema_values_and_revision_ledger(self):
        js_root = Path(os.environ['SYNTHETIC_JS_ROOT']) if os.environ.get('SYNTHETIC_JS_ROOT') else Path(__file__).resolve().parents[2] / 'javascript'
        js_path = js_root / 'utils/script-db-store.js'
        self.assertTrue(js_path.is_file(), f'Actual JS store not present: {js_path}')
        self.a.set('string', 'Python ✓')
        self.a.hset('hash', 'field', 'Python')
        self.a.rpush('list', 'a', 'b')
        self.a.sadd('set', 'a', 'b')
        self.a.zadd('zset', 1, 'a', 2, 'b')
        prior = self.a.read_record('string')['revision']
        program = r'''
import {DatabaseSync} from 'node:sqlite'
const {ScriptDbStore} = await import(process.env.SYNTHETIC_JS_STORE)
const database = new DatabaseSync(process.env.FAST_DB_PATH)
const a = new ScriptDbStore({database, scriptId: process.env.SYNTHETIC_A, now: () => 1700000000000})
const b = new ScriptDbStore({database, scriptId: process.env.SYNTHETIC_B, now: () => 1700000000000})
const assert = (value, expected) => { if(JSON.stringify(value) !== JSON.stringify(expected)) throw new Error(JSON.stringify({value, expected})) }
assert(await a.get('string'), 'Python ✓')
assert(await a.hgetall('hash'), {field:'Python'})
assert(await a.lrange('list',0,-1), ['a','b'])
assert(await a.smembers('set'), ['a','b'])
assert(await a.zrange('zset',0,-1,'withscores'), ['a','1','b','2'])
assert(await b.keys(), [])
await a.set('string', 'JavaScript ✓')
await a.hset('hash', 'js', 'JavaScript')
await a.rpush('list', 'c')
await a.sadd('set', 'c')
await a.zadd('zset', 3, 'c')
await a.set('deleted', 'before')
const beforeDelete = a.readRecord('deleted').revision
await a.del('deleted')
await a.set('deleted', 'after')
if(a.readRecord('deleted').revision <= beforeDelete) throw new Error('ABA ledger regression')
await b.set('string', 'B')
console.log(JSON.stringify({revision:a.readRecord('string').revision}))
database.close()
'''
        env = {**os.environ, 'FAST_DB_PATH': self.path, 'SYNTHETIC_A': A_ID, 'SYNTHETIC_B': B_ID,
               'SYNTHETIC_JS_STORE': js_path.as_uri()}
        result = subprocess.run(['node', '--input-type=module', '-e', program], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(json.loads(result.stdout)['revision'], prior)
        self.assertEqual(self.a.get('string'), 'JavaScript ✓')
        self.assertEqual(self.b.get('string'), 'B')
        self.assertEqual(self.a.hgetall('hash'), {'field': 'Python', 'js': 'JavaScript'})
        self.assertEqual(self.a.lrange('list', 0, -1), ['a', 'b', 'c'])
        self.assertEqual(self.a.smembers('set'), ['a', 'b', 'c'])
        self.assertEqual(self.a.zrange('zset', 0, -1, 'withscores'), ['a', '1', 'b', '2', 'c', '3'])
        self.assertEqual(self.a.get('deleted'), 'after')
        self.assertEqual(self.a.read_record('deleted')['revision'], 3)


class PeriodTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='fast-period-store-test-')
        self.path = str(Path(self.directory.name) / 'synthetic.sqlite')
        self.a = ScriptDbStore(database_path=self.path, script_id=A_ID)
        self.b = ScriptDbStore(database_path=self.path, script_id=B_ID)
        self.date = [datetime.date(2026, 10, 11)]
        self.scheduled = []
        self.cancelled = []
        self.errors = []
        def schedule(callback, delay):
            token = {'callback': callback, 'delay': delay}
            self.scheduled.append(token)
            return token
        self.periods = ScriptPeriodDataStore(
            store_for_identity=lambda identity: self.a if identity['scriptId'] == A_ID else self.b,
            bucket_for_period=lambda period: local_period_bucket(period, self.date[0]),
            on_error=lambda error, state: self.errors.append((current_script_identity()['scriptId'], error, state)),
            schedule=schedule, cancel=lambda token: self.cancelled.append(token),
        )
        self.env = patch.dict(os.environ, {'FAST_DB_PATH': self.path})
        self.env.start()

    def tearDown(self):
        self.periods.dispose()
        self.env.stop()
        self.directory.cleanup()

    def get(self, period='today', identity=A):
        return run_with_script_identity(identity, self.periods.get, period)

    def test_local_calendar_monday_cross_year_and_dst_boundaries(self):
        self.assertEqual(local_period_bucket('today', datetime.date(2026, 10, 11)), '2026-10-11')
        self.assertEqual(local_period_bucket('week', datetime.date(2026, 10, 11)), '2026-10-05')
        self.assertEqual(local_period_bucket('week', datetime.date(2026, 10, 12)), '2026-10-12')
        self.assertEqual(local_period_bucket('week', datetime.date(2027, 1, 1)), '2026-12-28')
        zone = ZoneInfo('America/New_York')
        for hour in (0, 1, 3, 23):
            value = datetime.datetime(2026, 3, 8, hour, tzinfo=zone)
            self.assertEqual(local_period_bucket('today', value), '2026-03-08')
            self.assertEqual(local_period_bucket('week', value), '2026-03-02')
        self.assertEqual(local_period_bucket('week', datetime.datetime(2026, 3, 9, 0, tzinfo=zone)), '2026-03-09')
        for fold in (0, 1):
            value = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=fold)
            self.assertEqual(local_period_bucket('week', value), '2026-10-26')

    def test_same_bucket_shared_and_retained_proxy_has_fixed_owner_date(self):
        old = self.get()
        self.assertIs(old, self.get())
        other = self.get(identity=B)
        self.assertIsNot(old, other)
        old['before'] = 1
        self.periods.flush(old)
        self.date[0] = datetime.date(2026, 10, 12)
        current = self.get()
        self.assertIsNot(old, current)
        current['new'] = 2
        run_with_script_identity(B, lambda: old.update(after=3))
        self.periods.flush(old)
        self.periods.flush(current)
        self.assertEqual(json.loads(self.a.get('__dataToday:2026-10-11')), {'before': 1, 'after': 3})
        self.assertEqual(json.loads(self.a.get('__dataToday:2026-10-12')), {'new': 2})
        self.assertEqual(self.b.keys(), [])
        self.assertEqual(self.a.ttl('__dataToday:2026-10-11'), 3 * 86400)
        week = self.get('week')
        week['value'] = True
        self.periods.flush(week)
        self.assertEqual(self.a.ttl('__dataWeek:2026-10-12'), 21 * 86400)

    def test_nested_dict_list_mutations_and_external_values_clone(self):
        value = self.get()
        external = {'values': [3, 1, 2], 'deep': {'x': 1}}
        value['nested'] = external
        external['values'].append(999)
        nested = value['nested']
        nested['deep']['x'] = 2
        nested['values'].insert(0, 4)
        self.assertEqual(nested['values'].pop(), 2)
        nested['values'].remove(4)
        nested['values'].append(0)
        nested['values'].extend([6, 5])
        nested['values'].sort()
        nested['values'].reverse()
        del nested['values'][1]
        nested['values'][1:2] = [7, 8]
        nested['values'] += [9]
        value['copy'] = {'values': nested['values']}
        nested['values'].append(10)
        value.update(extra={'remove': 1})
        value['extra'].setdefault('keep', 2)
        del value['extra']['remove']
        value['nested']['deep'].pop('x')
        self.assertEqual(self.periods.flush(value)['pending'], False)
        saved = json.loads(self.a.get('__dataToday:2026-10-11'))
        self.assertEqual(saved, {'nested': {'values': [6, 7, 8, 1, 0, 9, 10], 'deep': {}},
                                 'copy': {'values': [6, 7, 8, 1, 0, 9]}, 'extra': {'keep': 2}})
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_OBJECT_VALUE'):
            value['bad'] = float('nan')
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_OBJECT_VALUE'):
            value['bad'] = {1: 'non-string key'}
        self.assertNotIn('bad', value)

    def test_augmented_assignment_retains_owned_nested_proxy(self):
        value = self.get()
        value['items'] = [{'inner': []}]
        retained = value['items']
        value['items'] += [1]
        self.assertIs(value['items'], retained)
        retained.append(2)
        inner = retained[0]['inner']
        retained[0]['inner'] += ['first']
        self.assertIs(retained[0]['inner'], inner)
        inner.append('second')
        retained[0] |= {'x': True}
        self.periods.flush(value)
        self.assertEqual(json.loads(self.a.get('__dataToday:2026-10-11')),
                         {'items': [{'inner': ['first', 'second'], 'x': True}, 1, 2]})

    def test_delayed_failure_retains_pending_error_retry_and_owner(self):
        value = self.get()
        value['x'] = 1
        original = self.a.compare_and_set
        self.a.compare_and_set = lambda *args: (_ for _ in ()).throw(OSError('synthetic write failure'))
        callback = self.scheduled[-1]['callback']
        run_with_script_identity(B, callback)
        state = self.periods.state(value)
        self.assertTrue(state['pending'])
        self.assertFalse(state['saving'])
        self.assertEqual(state['error']['code'], 'FAST_STORAGE_WRITE_FAILED')
        self.assertEqual(value['x'], 1)
        self.assertEqual(self.errors[0][0], A_ID)
        self.assertIsNone(self.a.get('__dataToday:2026-10-11'))
        self.a.compare_and_set = original
        state = self.periods.retry(value)
        self.assertFalse(state['pending'])
        self.assertIsNone(state['error'])
        self.assertEqual(json.loads(self.a.get('__dataToday:2026-10-11')), {'x': 1})

    def test_stale_snapshot_conflict_visible_and_atomic_updates_are_separate(self):
        other_periods = ScriptPeriodDataStore(store_for_identity=lambda _: self.a,
            bucket_for_period=lambda _: '2026-10-11', schedule=lambda *args: object(), cancel=lambda _: None)
        try:
            first = self.get()
            second = run_with_script_identity(A, other_periods.get, 'today')
            first['first'] = 1
            second['second'] = 2
            self.periods.flush(first)
            with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_CONFLICT'):
                other_periods.flush(second)
            self.assertTrue(other_periods.state(second)['pending'])
            self.assertEqual(second['second'], 2)
            self.assertEqual(json.loads(self.a.get('__dataToday:2026-10-11')), {'first': 1})
            with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_PENDING_CHANGES'):
                other_periods.update(second, lambda document: document.update(counter=1))
            self.periods.update(first, lambda document: document.update(counter=document.get('counter', 0) + 1))
            self.periods.update(first, lambda document: document.update(counter=document.get('counter', 0) + 1))
            self.assertEqual(first['counter'], 2)
            async def invalid(document):
                return {}
            with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_ASYNC_UPDATE'):
                self.periods.update(first, invalid)
            with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_ASYNC_UPDATE'):
                self.periods.update(first, lambda document: invalid(document))
            self.assertEqual(first['counter'], 2)
        finally:
            other_periods.dispose()

    def test_atomic_update_uses_transaction_returned_revision(self):
        value = self.get()
        actual = self.a.atomic_update_record
        another = ScriptDbStore(database_path=self.path, script_id=A_ID)
        def racing(*args):
            committed = actual(*args)
            another.set('__dataToday:2026-10-11', '{"other":true}')
            return committed
        self.a.atomic_update_record = racing
        self.periods.update(value, lambda document: document.update(ours=True))
        self.assertEqual(self.periods.state(value)['revision'], 1)
        self.assertEqual(value.copy(), {'ours': True})
        value['later'] = True
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_CONFLICT'):
            self.periods.flush(value)
        self.assertEqual(json.loads(another.get('__dataToday:2026-10-11')), {'other': True})

    def test_nested_flush_cannot_acknowledge_an_uncommitted_outer_transaction(self):
        proxy = ScriptStorageProxy(lambda: self.path)
        periods = ScriptPeriodDataStore(store_for_identity=proxy.store_for_identity,
            bucket_for_period=lambda _: '2026-10-11', schedule=lambda *args: object(), cancel=lambda _: None)
        try:
            value = run_with_script_identity(A, periods.get, 'today')
            value['must_survive'] = 1
            rejected = []
            def outer(_):
                try:
                    periods.flush(value)
                except ScriptStorageError as error:
                    rejected.append(error.code)
                raise ValueError('rollback outer')
            with self.assertRaisesRegex(ValueError, 'rollback outer'):
                run_with_script_identity(A, proxy.atomic_update, 'outer', outer)
            self.assertEqual(rejected, ['FAST_STORAGE_TRANSACTION'])
            state = periods.state(value)
            self.assertTrue(state['pending'])
            self.assertIsNone(state['revision'])
            self.assertFalse(state['saving'])
            self.assertEqual(state['error']['code'], 'FAST_STORAGE_TRANSACTION')
            self.assertIsNone(run_with_script_identity(A, proxy.get, '__dataToday:2026-10-11'))
            self.assertIsNone(run_with_script_identity(A, proxy.get, 'outer'))
            periods.flush(value)
            self.assertEqual(json.loads(run_with_script_identity(A, proxy.get, '__dataToday:2026-10-11')), {'must_survive': 1})
            self.assertFalse(periods.state(value)['pending'])
        finally:
            periods.dispose()

    def test_nested_atomic_period_update_rejects_before_replacing_the_live_root(self):
        value = self.get()
        value['initial'] = 1
        self.periods.flush(value)
        before = self.a.read_record('__dataToday:2026-10-11')
        def outer(_):
            self.periods.update(value, lambda document: document.update(counter=1))
            return 'outer'
        with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_TRANSACTION'):
            self.a.atomic_update('outer', outer)
        self.assertEqual(value.copy(), {'initial': 1})
        self.assertEqual(self.periods.state(value)['revision'], before['revision'])
        self.assertEqual(self.a.read_record('__dataToday:2026-10-11'), before)
        self.assertIsNone(self.a.get('outer'))
        self.periods.update(value, lambda document: document.update(counter=1))
        self.assertEqual(value.copy(), {'initial': 1, 'counter': 1})

    def test_period_updater_reentrancy_rejects_and_retains_other_period_edits(self):
        value = self.get()
        week = self.get('week')
        week['must_survive'] = 1
        for operation in (lambda: self.periods.flush(value),
                          lambda: self.periods.update(value, lambda document: document),
                          lambda: self.periods.flush(week)):
            with self.assertRaisesRegex(ScriptStorageError, 'FAST_STORAGE_TRANSACTION'):
                self.periods.update(value, lambda document: operation())
            self.assertFalse(self.periods.state(value)['saving'])
            self.assertEqual(value.copy(), {})
            self.assertIsNone(self.a.get('__dataToday:2026-10-11'))
            self.assertTrue(self.periods.state(week)['pending'])
        self.periods.flush(week)
        self.assertEqual(json.loads(self.a.get('__dataWeek:2026-10-05')), {'must_survive': 1})

    def test_new_edits_during_save_remain_pending(self):
        value = self.get()
        value['x'] = 1
        entered, resume = threading.Event(), threading.Event()
        actual = self.a.compare_and_set
        def waiting(*args):
            entered.set()
            self.assertTrue(resume.wait(5))
            return actual(*args)
        self.a.compare_and_set = waiting
        errors = []
        def save():
            try:
                self.periods.flush(value)
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=save)
        thread.start()
        self.assertTrue(entered.wait(5))
        value['x'] = 2
        resume.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(self.periods.state(value)['pending'])
        self.assertEqual(json.loads(self.a.get('__dataToday:2026-10-11')), {'x': 1})
        self.a.compare_and_set = actual
        self.periods.flush(value)
        self.assertEqual(json.loads(self.a.get('__dataToday:2026-10-11')), {'x': 2})

    def test_real_background_timer_automatically_saves_nested_edits(self):
        committed = threading.Event()
        real_compare = self.a.compare_and_set
        def notified(*args):
            result = real_compare(*args)
            committed.set()
            return result
        self.a.compare_and_set = notified
        automatic = ScriptPeriodDataStore(store_for_identity=lambda _: self.a,
            bucket_for_period=lambda _: '2026-10-11', delay=0.01)
        try:
            value = run_with_script_identity(A, automatic.get, 'today')
            value['nested'] = {'items': []}
            value['nested']['items'].append(1)
            self.assertTrue(committed.wait(5))
            self.assertEqual(json.loads(self.a.get('__dataToday:2026-10-11')), {'nested': {'items': [1]}})
        finally:
            automatic.dispose()
            self.a.compare_and_set = real_compare

    @unittest.skipUnless(shutil.which('node'), 'Node is required for actual shared-period verification')
    def test_actual_python_javascript_share_period_objects(self):
        today, week = self.get(), self.get('week')
        today['python'] = {'items': [1]}
        week['pythonWeek'] = True
        self.periods.flush(today)
        self.periods.flush(week)
        js_root = (Path(os.environ['SYNTHETIC_JS_ROOT']) if os.environ.get('SYNTHETIC_JS_ROOT') else Path(__file__).resolve().parents[2] / 'javascript') / 'utils'
        program = r'''
import {DatabaseSync} from 'node:sqlite'
const {ScriptDbStore} = await import(process.env.SYNTHETIC_JS_STORE)
const {createPeriodDataStore} = await import(process.env.SYNTHETIC_JS_PERIOD)
const {runWithScriptIdentity} = await import(process.env.SYNTHETIC_JS_IDENTITY)
const database = new DatabaseSync(process.env.FAST_DB_PATH)
const store = new ScriptDbStore({database, scriptId:process.env.SYNTHETIC_A})
const periods = createPeriodDataStore({storeForIdentity:()=>store,
  bucketForPeriod:period=>period === 'today' ? '2026-10-11' : '2026-10-05',
  schedule:()=>({}), cancel:()=>{}})
await runWithScriptIdentity({kind:'script',scriptId:process.env.SYNTHETIC_A,entryFile:'/synthetic/a.js',language:'javascript'}, async()=>{
  const today = periods.get('today'), week = periods.get('week')
  if(today.python.items[0] !== 1 || week.pythonWeek !== true) throw new Error('Python period value missing')
  today.python.items.push(2)
  today.javascript = true
  week.javascriptWeek = true
  await periods.flush(today)
  await periods.flush(week)
})
periods.dispose();database.close();console.log('shared period objects passed')
'''
        env = {**os.environ, 'FAST_DB_PATH': self.path, 'SYNTHETIC_A': A_ID,
               'SYNTHETIC_JS_STORE': (js_root / 'script-db-store.js').as_uri(),
               'SYNTHETIC_JS_PERIOD': (js_root / 'script-period-data.js').as_uri(),
               'SYNTHETIC_JS_IDENTITY': (js_root / 'script-identity.js').as_uri()}
        result = subprocess.run(['node', '--input-type=module', '-e', program], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        reloaded = ScriptPeriodDataStore(store_for_identity=lambda _: self.a,
            bucket_for_period=lambda period: '2026-10-11' if period == 'today' else '2026-10-05',
            schedule=lambda *args: object(), cancel=lambda _: None)
        try:
            self.assertEqual(run_with_script_identity(A, reloaded.get, 'today').copy(),
                             {'python': {'items': [1, 2]}, 'javascript': True})
            self.assertEqual(run_with_script_identity(A, reloaded.get, 'week').copy(),
                             {'pythonWeek': True, 'javascriptWeek': True})
        finally:
            reloaded.dispose()

    def test_period_missing_identity_fails_before_store_access(self):
        with self.assertRaisesRegex(RuntimeError, 'FAST_SCRIPT_IDENTITY_UNKNOWN'):
            self.periods.get('today')
        with self.assertRaisesRegex(RuntimeError, 'FAST_SCRIPT_IDENTITY_WRITE_UNAVAILABLE'):
            run_with_script_identity({**A, 'scriptId': None}, self.periods.get, 'today')
        self.assertFalse(Path(self.path).exists())


if __name__ == '__main__':
    unittest.main()
