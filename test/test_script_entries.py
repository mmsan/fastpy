"""Actual entry definitions, synthetic functional files and SQLite; no fast/f startup import."""
import ast
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import traceback
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils.script_identity import canonical_script_id, current_script_identity, run_with_script_context, run_with_script_identity
from utils.script_identity_host import PythonScriptIdentityResolver
from utils.script_db_store import ScriptStorageProxy
from utils.script_period_data import ScriptPeriodDataStore

A_ID = '11111111-1111-4111-8111-111111111111'
B_ID = '22222222-2222-4222-8222-222222222222'
A = dict(kind='script', scriptId=A_ID, entryFile='/synthetic/cmd/a.py', language='python')


class ClipboardEntryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='fast-clipboard-identity-')
        self.root = Path(os.path.realpath(self.directory.name))
        self.file = self.root / 'clipboard_cmd/text/entry.py'
        self.file.parent.mkdir(parents=True)
        self.path = str(self.root / 'synthetic.sqlite')
        self.db = ScriptStorageProxy(lambda: self.path)
        self.periods = ScriptPeriodDataStore(store_for_identity=self.db.store_for_identity,
            bucket_for_period=lambda _: '2026-10-11', schedule=lambda *args: object(), cancel=lambda _: None)
        self.logs, self.imports = [], []
        owner = self
        class Facade:
            db = owner.db
            os = os
            path = types.SimpleNamespace(realpath=lambda name: str(owner.root/name),
                exists=os.path.exists, join=os.path.join)
            states = types.SimpleNamespace(hasPerfectMatch=False)
            @property
            def dataToday(self):
                return owner.periods.get('today')
            def flushData(self, value):
                return owner.periods.flush(value)
            def import_(self, path):
                owner.imports.append(current_script_identity()['scriptId'])
                module = types.SimpleNamespace()
                namespace = dict(f=self, current_script_identity=current_script_identity)
                exec(compile(Path(path).read_bytes(), path, 'exec'), namespace)
                module.__dict__.update(namespace)
                return module
            def log(self, value, **kwargs):
                owner.logs.append((current_script_identity()['scriptId'], value))
            def error(self, value, **kwargs):
                identity = current_script_identity()
                owner.logs.append((identity['scriptId'] if identity else None, value))
            def to(self, source, target):
                target.__dict__.update(vars(source))
            def toDict(self, value):
                return value if isinstance(value, dict) else vars(value)
        self.facade = Facade()
        self.resolver = PythonScriptIdentityResolver(str(self.root), lambda _: (_ for _ in ()).throw(AssertionError('No ID write is expected')))
        source = Path(__file__).resolve().parents[1] / 'fast.py'
        tree = ast.parse(source.read_bytes(), filename=str(source))
        names = {'_validate_caller_identity', '_python_entry_identity', '_assert_python_identity_unique', '_managed_python_entry'}
        selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        entry = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'HandleMsg')
        selected.append(ast.ClassDef(name=entry.name, bases=[], keywords=[], decorator_list=[],
            body=[node for node in entry.body if isinstance(node, ast.FunctionDef) and node.name == 'clipboardContent']))
        program = ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[]))
        self.namespace = dict(f=self.facade, canonical_script_id=canonical_script_id,
            run_with_script_identity=run_with_script_identity, run_with_script_context=run_with_script_context,
            _python_identity_resolver=self.resolver, traceback=traceback, Clipboard=types.SimpleNamespace,
            clipboardRunsDict={}, idIndex=0, _=types.SimpleNamespace())
        exec(compile(program, str(source), 'exec'), self.namespace)
        self.handle = self.namespace['HandleMsg'].clipboardContent

    def tearDown(self):
        self.periods.dispose()
        self.directory.cleanup()

    def write_entry(self, error=False):
        source = (f'# >> Synthetic clipboard entry\n# @id {B_ID}\n'
            "f.db.set('import', current_script_identity()['scriptId'])\nf.log('import')\n"
            "def getCmds(clip):\n    f.db.set('getCmds', current_script_identity()['scriptId'])\n"
            "    value = f.dataToday\n    value['clipboard'] = clip.text\n    f.flushData(value)\n"
            "    f.log('getCmds')\n" + ("    raise ValueError('synthetic callback failure')\n" if error else "    return None\n"))
        self.file.write_text(source, encoding='utf-8')
        return self.file.read_bytes()

    def test_unknown_dispatch_uses_target_for_import_storage_period_data_and_logging(self):
        before = self.write_entry()
        self.handle(types.SimpleNamespace(type='text', text='fixture'))
        self.assertIsNone(current_script_identity())
        self.assertEqual(self.imports, [B_ID])
        self.assertEqual(self.logs, [(B_ID, 'import'), (B_ID, 'getCmds')])
        self.assertEqual(run_with_script_identity(dict(kind='script', scriptId=B_ID, entryFile=str(self.file), language='python'), self.db.get, 'import'), B_ID)
        self.assertEqual(json.loads(run_with_script_identity(dict(kind='script', scriptId=B_ID, entryFile=str(self.file), language='python'), self.db.get, '__dataToday:2026-10-11')), {'clipboard': 'fixture'})
        self.assertEqual(self.file.read_bytes(), before)

    def test_known_caller_restores_after_target_import_and_callback(self):
        self.write_entry()
        seen = []
        def caller():
            seen.append(current_script_identity()['scriptId'])
            self.handle(types.SimpleNamespace(type='text', text='fixture', callerIdentity=A))
            seen.append(current_script_identity()['scriptId'])
        run_with_script_identity(A, caller)
        self.assertEqual(seen, [A_ID, A_ID])
        self.assertEqual(self.imports, [B_ID])
        self.assertEqual(self.logs, [(B_ID, 'import'), (B_ID, 'getCmds')])
        with closing(sqlite3.connect(self.path)) as database, database:
            self.assertEqual({row[0] for row in database.execute('SELECT script_id FROM script_store_records')}, {B_ID})

    def test_callback_exception_logs_as_target_and_restores_caller(self):
        self.write_entry(error=True)
        def caller():
            self.handle(types.SimpleNamespace(type='text', text='fixture'))
            self.assertEqual(current_script_identity()['scriptId'], A_ID)
        run_with_script_identity(A, caller)
        self.assertEqual([identity for identity, _ in self.logs], [B_ID, B_ID, B_ID])
        self.assertIn('synthetic callback failure', self.logs[-1][1])
        self.assertIsNone(current_script_identity())


if __name__ == '__main__':
    unittest.main()
