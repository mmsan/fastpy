"""Synthetic resolver/RPC failures only. Real TxF is verified by the Host fixture."""
from contextlib import closing
import copy
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from utils.script_identity import run_with_script_identity, set_script_identity_resolver, current_script_identity
from utils.script_identity_host import PythonScriptIdentityResolver, PythonIdentityRpc
from utils.script_identity_source import inspect_python_identity, plan_missing_python_identity
from utils.script_source_snapshot import protected_source, functional_files
from utils.script_db_store import ScriptStorageProxy


@unittest.skipUnless(os.name == 'nt', 'Windows original-object read leases are required')
class ProtectedResolverTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='fast-python-identity-synthetic-')
        self.root = Path(os.path.realpath(self.directory.name))
        (self.root / 'cmd').mkdir()
        self.file = self.root / 'cmd' / 'entry.py'
        self.before = b'\xef\xbb\xbf#!/bin/python\r\n# coding: utf-8\r\n# command header\r\nvalue = 0\r\n'
        self.file.write_bytes(self.before)
        self.calls, self.mode = [], 'success'
        self.resolver = PythonScriptIdentityResolver(self.root, self.rpc)
        set_script_identity_resolver(self.resolver)
        self.paths = []
        self.db = self.root / 'synthetic.sqlite'
        self.facade = ScriptStorageProxy(lambda: self.paths.append(True) or str(self.db))

    def tearDown(self):
        set_script_identity_resolver(None)
        self.directory.cleanup()

    def rpc(self, operation, target, edit):
        self.calls.append(operation)
        if self.mode == 'reject':
            return {'ok': False, 'error': {'code': 'IDENTITY_REPAIR_WRITER_UNAVAILABLE'}}
        before = self.file.read_bytes()
        if operation == 'assignMissingPythonScriptIdentity':
            plan = plan_missing_python_identity(before, edit['newToken'])
            self.assertEqual({key: plan[key] for key in ('offset', 'text', 'newId', 'newToken')}, edit)
            self.file.write_bytes(before[:plan['offset']] + plan['bytes'] + before[plan['offset']:])
            if self.mode == 'lost':
                self.mode = 'success'
                raise TimeoutError('synthetic reply lost after commit')
        with protected_source(self.file, self.root) as snapshot:
            metadata = inspect_python_identity(snapshot.source)
            receipt = {'committed': True, 'id': metadata['scriptId'], 'sourceId': metadata['sourceId'],
                       'relativePath': target['relativePath'], 'sourceSha256': snapshot.sha256, 'sourceFileId': snapshot.file_id}
        if self.mode == 'bad-receipt':
            receipt['sourceSha256'] = '0' * 64
        return {'ok': True, 'result': receipt}

    def entry(self):
        return self.resolver.observe_entry(self.file)

    def test_discovery_and_logs_never_promote_or_open_storage(self):
        identity = self.entry()
        run_with_script_identity(identity, lambda: self.assertIsNone(current_script_identity()['scriptId']))
        self.assertEqual(self.file.read_bytes(), self.before)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.paths, [])
        self.assertFalse(self.db.exists())

    def test_first_read_promotes_before_database_path_and_preserves_bytes_object(self):
        with protected_source(self.file, self.root) as original:
            object_id = original.object_id
        identity = self.entry()
        self.assertIsNone(run_with_script_identity(identity, self.facade.get, 'unknown'))
        self.assertEqual(self.calls, ['assignMissingPythonScriptIdentity'])
        with protected_source(self.file, self.root) as written:
            self.assertEqual(written.object_id, object_id)
            marker = b'# @id ' + inspect_python_identity(written.source)['sourceId'].encode('ascii') + b'\r\n'
            self.assertEqual(written.source.replace(marker, b'', 1), self.before)
        self.assertEqual(self.paths, [True])

    def test_rejected_writer_has_zero_source_and_database_effects(self):
        self.mode = 'reject'
        identity = self.entry()
        with self.assertRaisesRegex(RuntimeError, 'WRITER_UNAVAILABLE'):
            run_with_script_identity(identity, self.facade.set, 'key', 'must not exist')
        self.assertEqual(self.file.read_bytes(), self.before)
        self.assertFalse(self.db.exists())
        self.assertEqual(self.paths, [])

    def test_lost_receipt_reuses_exact_written_token_before_first_record(self):
        self.mode = 'lost'
        identity = self.entry()
        with self.assertRaises(TimeoutError):
            run_with_script_identity(identity, self.facade.set, 'key', 'value')
        committed = self.file.read_bytes()
        self.assertFalse(self.db.exists())
        run_with_script_identity(identity, self.facade.set, 'key', 'value')
        self.assertEqual(self.file.read_bytes(), committed)
        self.assertEqual(self.calls, ['assignMissingPythonScriptIdentity', 'verifyPythonScriptIdentity'])
        with closing(sqlite3.connect(self.db)) as database:
            self.assertEqual(database.execute('SELECT count(*) FROM script_store_records').fetchone()[0], 1)

    def test_unconfirmed_receipt_is_rejected_and_retains_id_for_retry(self):
        self.mode = 'bad-receipt'
        identity = self.entry()
        with self.assertRaisesRegex(RuntimeError, 'WRITE_UNCONFIRMED'):
            run_with_script_identity(identity, self.facade.set, 'key', 'value')
        written = self.file.read_bytes()
        self.assertFalse(self.db.exists())
        self.mode = 'success'
        run_with_script_identity(identity, self.facade.set, 'key', 'value')
        self.assertEqual(self.file.read_bytes(), written)

    def test_content_change_and_object_replacement_fail_before_rpc(self):
        identity = self.entry()
        self.file.write_bytes(self.before + b'# changed\r\n')
        with self.assertRaisesRegex(RuntimeError, 'SOURCE_CHANGED'):
            run_with_script_identity(identity, self.facade.get, 'key')
        self.file.write_bytes(self.before)
        replacement = self.file.with_name('replacement.tmp')
        replacement.write_bytes(self.before)
        os.replace(replacement, self.file)
        with self.assertRaisesRegex(RuntimeError, 'SOURCE_CHANGED'):
            run_with_script_identity(identity, self.facade.get, 'key')
        self.assertFalse(self.db.exists())
        self.assertEqual(self.calls, [])

    def test_duplicate_invalid_linked_and_auxiliary_sources_reject(self):
        self.file.write_bytes(b'# @id 11111111-1111-4111-8111-111111111111\nx = 0\n')
        other = self.file.with_name('other.py')
        other.write_bytes(self.file.read_bytes())
        with self.assertRaisesRegex(RuntimeError, 'DUPLICATE'):
            self.entry()
        other.unlink()
        os.link(self.file, other)
        with self.assertRaisesRegex(RuntimeError, 'SOURCE_CHANGED'):
            self.entry()
        other.unlink()
        auxiliary = self.root / 'helper.py'
        auxiliary.write_bytes(b'x = 1\n')
        with self.assertRaisesRegex(RuntimeError, 'SOURCE_CHANGED'):
            self.resolver.observe_entry(auxiliary)
        self.file.write_bytes(b'# @id bad\nx = 1\n')
        with self.assertRaises(ValueError):
            self.entry()
        self.assertFalse(self.db.exists())

    def test_two_concurrent_first_calls_share_the_same_persistent_id(self):
        identities = [self.entry(), self.entry()]
        errors = []
        barrier = threading.Barrier(2)
        def worker(identity):
            try:
                barrier.wait(5)
                run_with_script_identity(identity, self.facade.incr, 'counter')
            except BaseException as error:
                errors.append(error)
        threads = [threading.Thread(target=worker, args=(identity,)) for identity in identities]
        for thread in threads: thread.start()
        for thread in threads: thread.join(10); self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.calls.count('assignMissingPythonScriptIdentity'), 1)
        fresh = self.entry()
        self.assertEqual(run_with_script_identity(fresh, self.facade.get, 'counter'), '2')


class RpcReceiptTests(unittest.TestCase):
    def test_generation_and_request_binding_and_stale_session_fail_closed(self):
        session = ((('x-fast-open-token', 'synthetic'),), 'synthetic credential', 'synthetic generation')
        class Auth:
            current = session
            def identity_session(self, timeout): return self.current
        auth = Auth()
        def transport(body, metadata, timeout):
            self.assertEqual(metadata, session[0]); self.assertEqual(timeout, 8)
            return {'ok': True, 'version': 1, 'requestId': body['requestId'], 'generation': body['generation'], 'result': {}}
        rpc = PythonIdentityRpc(transport, auth)
        self.assertTrue(rpc('verifyPythonScriptIdentity', {}, None)['ok'])
        bad = PythonIdentityRpc(lambda body, metadata, timeout: {'ok': True, 'version': 1, 'requestId': body['requestId'], 'generation': 'stale'}, auth)
        with self.assertRaisesRegex(RuntimeError, 'WRITE_UNCONFIRMED'):
            bad('verifyPythonScriptIdentity', {}, None)
        def rotate(body, metadata, timeout):
            auth.current = None
            return transport(body, metadata, timeout)
        with self.assertRaisesRegex(RuntimeError, 'SESSION_UNAVAILABLE'):
            PythonIdentityRpc(rotate, auth)('verifyPythonScriptIdentity', {}, None)


if __name__ == '__main__':
    unittest.main()
