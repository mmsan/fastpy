"""Dependency boundaries only; never launch Fast, authenticate, or open a real DB."""
import builtins
import importlib.abc
import importlib.util
import io
import os
from pathlib import Path
import re
import sys
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utils.optional_dependencies import require_optional, optional_module_attribute

OPTIONAL = {'numpy', 'pandas', 'matplotlib', 'PIL', 'cv2', 'pymysql', 'pydub'}
CHARTS = ['angle', 'bar', 'pie', 'scatter_plot', 'scatter_plot_with_linear', 'stacked_histogram']

class BlockOptional(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in OPTIONAL:
            raise ModuleNotFoundError('Test package intentionally absent', name=fullname.split('.')[0])


def load_module(relative, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

class OptionalDependencyTests(unittest.TestCase):
    def test_success_returns_original_module(self):
        import json
        self.assertIs(require_optional('json', 'unused.txt', 'fixture'), json)

    def test_missing_requested_root_has_actionable_current_interpreter_command(self):
        missing = ModuleNotFoundError('missing', name='pandas')
        with mock.patch('utils.optional_dependencies.importlib.import_module', side_effect=missing):
            with self.assertRaises(ModuleNotFoundError) as result:
                require_optional('pandas', 'requirements-charts.txt', '散点图')
        self.assertEqual(result.exception.name, 'pandas')
        self.assertIs(result.exception.__cause__, missing)
        self.assertIn(sys.executable, str(result.exception))
        self.assertIn(str(ROOT / 'requirements-charts.txt'), str(result.exception))
        self.assertIn('散点图', str(result.exception))

    def test_broken_installed_packages_are_not_misreported(self):
        errors = [ModuleNotFoundError('transitive missing', name='dateutil'),
                  ImportError('DLL load failed'), ValueError('numpy ABI mismatch')]
        for original in errors:
            with self.subTest(error=type(original).__name__):
                with mock.patch('utils.optional_dependencies.importlib.import_module', side_effect=original):
                    with self.assertRaises(type(original)) as result:
                        require_optional('pandas', 'requirements-charts.txt', '散点图')
                self.assertIs(result.exception, original)

    def test_optional_module_imports_and_clear_invocation_errors(self):
        # Run in a clean process/venv, not after importing optional packages.
        self.assertFalse(OPTIONAL.intersection(sys.modules))
        blocker = BlockOptional()
        sys.meta_path.insert(0, blocker)
        try:
            with mock.patch.dict(sys.modules, {'f': types.SimpleNamespace(re=re, path=os.path)}):
                for name in CHARTS:
                    with self.subTest(chart=name):
                        module = load_module(f'cmd/{name}.py', f'fixture_{name}')
                        self.assertNotIn('plt', vars(module))
                        with self.assertRaises(AttributeError):
                            getattr(module, 'unknown_fixture_attribute')
                        with self.assertRaises(ModuleNotFoundError) as alias_error:
                            getattr(module, next(iter(module._OPTIONAL_MODULES)))
                        self.assertIn('requirements-charts.txt', str(alias_error.exception))
                        with self.assertRaises(ModuleNotFoundError) as result:
                            module.main('x10 y20')
                        self.assertIn('requirements-charts.txt', str(result.exception))
                sql = load_module('api/mysql_batch.py', 'fixture_mysql')
                with self.assertRaises(ModuleNotFoundError) as result:
                    sql.run_sql()
                self.assertIn('requirements-mysql.txt', str(result.exception))
                facade = types.SimpleNamespace(re=re, show=mock.Mock())
                with mock.patch.object(builtins, 'f', facade, create=True):
                    demo = load_module('cmd/demo.py', 'fixture_demo')
                    self.assertNotIn('f', vars(demo))
                    demo.main(None)
                    demo.main('  hello   world  ')
                    self.assertEqual(facade.show.call_args_list, [
                        mock.call('Hello, FastPy!'), mock.call('hello world')])
        finally:
            sys.meta_path.remove(blocker)

    def test_f_facade_import_with_core_only_and_no_runtime_or_database(self):
        # Real facade + core packages; Windows transport deliberately replaced.
        # This is not a Windows startup/integration test.
        def forbidden(*args, **kwargs):
            raise AssertionError('Runtime/DB access forbidden in this fixture')
        channel = types.SimpleNamespace(
            db=types.SimpleNamespace(_storage=types.SimpleNamespace(store_for_identity=forbidden)),
            Channels=types.SimpleNamespace(log=forbidden, show=forbidden, error=forbidden),
        )
        actual_open = builtins.open
        def fixture_open(file, *args, **kwargs):
            if os.fspath(file) == str(ROOT / 'config.yml'):
                return io.StringIO('{}')
            return actual_open(file, *args, **kwargs)
        blocker = BlockOptional()
        sys.meta_path.insert(0, blocker)
        try:
            spec = importlib.util.spec_from_file_location('f', ROOT / 'f.py')
            module = importlib.util.module_from_spec(spec)
            with mock.patch.dict(sys.modules, {'f': module, 'utils.channel': channel}), \
                    mock.patch('builtins.open', side_effect=fixture_open), \
                    mock.patch('sqlite3.connect', side_effect=forbidden):
                spec.loader.exec_module(module)
                self.assertEqual(module.toObj({'value': 3}).value, 3)
                msg = module.toObj({'arguments': '3 5 8', 'ds': {'0': '三'}, 'args': [{'a-b': 5}]})
                self.assertEqual(msg.arguments, '3 5 8')
                self.assertEqual(vars(msg.ds)['0'], '三')
                self.assertEqual(vars(msg.args[0])['a-b'], 5)
                self.assertEqual(module.normalizeLocale('zh_CN'), 'zh-CN')
                self.assertFalse(OPTIONAL.intersection(sys.modules))
        finally:
            sys.meta_path.remove(blocker)

    def test_module_alias_is_lazy_cached_and_preserves_explicit_overrides(self):
        namespace = {'__name__': 'fixture'}
        module = object()
        with mock.patch('utils.optional_dependencies.require_optional', return_value=module) as load:
            self.assertIs(optional_module_attribute(namespace, {'np': 'numpy'}, 'np', 'x', 'x'), module)
            self.assertIs(optional_module_attribute(namespace, {'np': 'numpy'}, 'np', 'x', 'x'), module)
            self.assertEqual(load.call_count, 1)
            namespace['np'] = None  # Do not silently replace even a falsey override.
            self.assertIsNone(optional_module_attribute(namespace, {'np': 'numpy'}, 'np', 'x', 'x'))
            self.assertEqual(load.call_count, 1)
        with self.assertRaises(AttributeError):
            optional_module_attribute(namespace, {'np': 'numpy'}, 'unknown', 'x', 'x')

    def test_core_protocol_dependencies_import(self):
        import grpc
        from proto import bus_pb2, bus_pb2_grpc
        self.assertEqual(bus_pb2.BusMessage(topic='fixture').topic, 'fixture')
        self.assertTrue(callable(grpc.insecure_channel))
        self.assertTrue(callable(bus_pb2_grpc.MessageBusStub))

    def test_full_requirements_preserve_previous_ten_pins(self):
        def entries(path):
            result = set()
            for line in path.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                if line.startswith('-r '):
                    result.update(entries(ROOT / line[3:]))
                else:
                    result.add(line)
            return result
        expected = {'grpcio==1.83.0', 'protobuf==7.35.1', 'pydash==7.0.6', 'PyYAML==6.0.1',
                    'numpy==1.25.1', 'matplotlib==3.7.2', 'pandas==2.0.3', 'opencv-python==4.8.0.74',
                    'Pillow==10.0.0', 'PyMySQL==1.1.1'}
        self.assertEqual(entries(ROOT / 'requirements-all.txt'), expected)
        self.assertEqual(len(entries(ROOT / 'requirements.txt')), 4)

if __name__ == '__main__':
    unittest.main()
