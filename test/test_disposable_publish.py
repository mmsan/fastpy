import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('publisher', Path(__file__).resolve().parents[1] / 'publish_github.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


class DisposablePublishTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'source'
        self.root.mkdir()
        self.remote = self.base / 'remote.git'
        self.remote.mkdir()
        self.target = patch.object(p, 'TARGET', str(self.remote))
        self.target.start()
        self.addCleanup(self.target.stop)
        p.git(self.remote, 'init', '--bare', '-b', 'main')
        mapping = {'config.yml': 'config.example.yml', 'api/mysql_batch.py': 'publish-examples/mysql_batch.py',
                   'PUBLISHING.md': 'PUBLISHING.md', 'publish-files.json': 'publish-files.json', 'app.py': 'app.py'}
        (self.root / 'publish-files.json').write_text(json.dumps(mapping))
        (self.root / 'config.example.yml').write_text('password: ""\n')
        (self.root / 'config.yml').write_text('PRIVATE LOCAL CONFIG DO NOT UPLOAD')
        (self.root / 'publish-examples').mkdir()
        (self.root / 'publish-examples/mysql_batch.py').write_text('def run():\n    pass\n')
        (self.root / 'PUBLISHING.md').write_text(p.MARKER)
        (self.root / 'app.py').write_text('VALUE = 1\n')
        (self.root / '.git').mkdir()
        (self.root / '.git/old-history').write_text('PRIVATE OLD HISTORY')
        (self.root / '.github-publish/repo').mkdir(parents=True)
        (self.root / '.github-publish/repo/keep').write_text('LEGACY RECOVERY')
        self.seed = self.base / 'seed'
        self.seed.mkdir()
        p.git(self.seed, 'init', '-b', 'main')
        p.git(self.seed, 'config', 'user.name', 'test')
        p.git(self.seed, 'config', 'user.email', 'test@example.invalid')
        _, files, _ = p.build_snapshot(self.root)
        for name, data in files.items():
            dest = self.seed / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        p.git(self.seed, 'add', '.')
        p.git(self.seed, 'commit', '-m', 'clean publication')
        p.git(self.seed, 'remote', 'add', 'origin', str(self.remote))
        p.git(self.seed, 'push', 'origin', 'main')
        self.initial = p.head(self.seed)
        self.created = []
        real_temp = p.tempfile.TemporaryDirectory
        def capture(*args, **kwargs):
            directory = real_temp(*args, **kwargs)
            self.created.append(Path(directory.name))
            return directory
        self.factory = patch.object(p.tempfile, 'TemporaryDirectory', side_effect=capture)
        self.factory.start()
        self.addCleanup(self.factory.stop)

    def accept(self):
        return p.publish(self.root, self.initial)

    def assert_preserved(self):
        self.assertEqual((self.root / 'config.yml').read_text(), 'PRIVATE LOCAL CONFIG DO NOT UPLOAD')
        self.assertEqual((self.root / '.git/old-history').read_text(), 'PRIVATE OLD HISTORY')
        self.assertEqual((self.root / '.github-publish/repo/keep').read_text(), 'LEGACY RECOVERY')
        self.assertFalse((self.root / p.LOCK_NAME).exists())
        for path in self.created:
            self.assertFalse(path.exists(), str(path))

    def test_success_single_source_and_idempotence(self):
        self.accept()
        (self.root / 'app.py').write_text('VALUE = 2\n')
        sha = p.publish(self.root)
        self.assertNotEqual(sha, self.initial)
        self.assertEqual(p.publish(self.root), sha)
        self.assertEqual(p.read_state(self.root)['confirmed'], sha)
        self.assertIsNone(p.read_state(self.root)['pending'])
        self.assertEqual(p.git(self.remote, 'show', 'main:config.yml').stdout, (self.root / 'config.example.yml').read_bytes())
        self.assert_preserved()

    def test_no_receipt_fails_without_temp_checkout(self):
        with self.assertRaises(p.PublishError):
            p.publish(self.root)
        self.assertEqual(self.created, [])
        self.assert_preserved()

    def test_wrong_baseline_does_not_initialize(self):
        with self.assertRaises(p.PublishError):
            p.publish(self.root, '0' * 40)
        self.assertIsNone(p.read_state(self.root))
        self.assert_preserved()

    def test_remote_change_rejected_without_overwrite(self):
        self.accept()
        (self.seed / 'app.py').write_text('VALUE = 99\n')
        p.git(self.seed, 'commit', '-am', 'remote change')
        p.git(self.seed, 'push', 'origin', 'main')
        changed = p.head(self.seed)
        with self.assertRaisesRegex(p.PublishError, 'GitHub changed'):
            p.publish(self.root)
        self.assertEqual(p.head(self.remote, 'main'), changed)
        self.assertEqual(p.read_state(self.root)['confirmed'], self.initial)
        self.assert_preserved()

    def test_lost_push_response_recovered(self):
        self.accept()
        (self.root / 'app.py').write_text('VALUE = 2\n')
        real_git = p.git
        def uncertain(repo, *args, **kwargs):
            result = real_git(repo, *args, **kwargs)
            if args[0] == 'push':
                raise p.PublishError('simulated lost response after accepted push')
            return result
        with patch.object(p, 'git', side_effect=uncertain):
            with self.assertRaises(p.PublishError):
                p.publish(self.root)
        pending = p.read_state(self.root)['pending']
        self.assertEqual(pending, p.head(self.remote, 'main'))
        self.assert_preserved()
        self.assertEqual(p.publish(self.root), pending)
        self.assertIsNone(p.read_state(self.root)['pending'])
        self.assert_preserved()

    def test_rejected_push_retry(self):
        self.accept()
        (self.root / 'app.py').write_text('VALUE = 2\n')
        real_git = p.git
        def rejected(repo, *args, **kwargs):
            if args[0] == 'push':
                raise p.PublishError('simulated offline before push')
            return real_git(repo, *args, **kwargs)
        with patch.object(p, 'git', side_effect=rejected):
            with self.assertRaises(p.PublishError):
                p.publish(self.root)
        self.assertIsNotNone(p.read_state(self.root)['pending'])
        self.assertEqual(p.head(self.remote, 'main'), self.initial)
        self.assert_preserved()
        self.assertNotEqual(p.publish(self.root), self.initial)
        self.assert_preserved()

    def test_interrupt_cleans_only_owned_temporary_directory(self):
        self.accept()
        unrelated = self.base / 'fastpy-publish-user-backup'
        unrelated.mkdir()
        (self.root / 'app.py').write_text('VALUE = 2\n')
        real_git = p.git
        def interrupted(repo, *args, **kwargs):
            if args[0] == 'commit':
                raise KeyboardInterrupt()
            return real_git(repo, *args, **kwargs)
        with patch.object(p, 'git', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                p.publish(self.root)
        self.assertTrue(unrelated.exists())
        self.assert_preserved()

    def test_nonforce_push_rejects_remote_race(self):
        self.accept()
        (self.root / 'app.py').write_text('VALUE = 2\n')
        real_git = p.git
        raced = []
        def race(repo, *args, **kwargs):
            if args[0] == 'push' and not raced:
                raced.append(True)
                (self.seed / 'app.py').write_text('VALUE = 99\n')
                real_git(self.seed, 'commit', '-am', 'concurrent change')
                real_git(self.seed, 'push', 'origin', 'main')
            return real_git(repo, *args, **kwargs)
        with patch.object(p, 'git', side_effect=race):
            with self.assertRaises(p.PublishError):
                p.publish(self.root)
        concurrent = p.head(self.seed)
        self.assertEqual(p.head(self.remote, 'main'), concurrent)
        with self.assertRaisesRegex(p.PublishError, 'GitHub changed'):
            p.publish(self.root)
        self.assertEqual(p.head(self.remote, 'main'), concurrent)
        self.assert_preserved()

    def test_source_edit_during_run_stops_without_push(self):
        self.accept()
        real_git = p.git
        def edit(repo, *args, **kwargs):
            result = real_git(repo, *args, **kwargs)
            if args[0] == 'checkout':
                (self.root / 'app.py').write_text('VALUE = 3\n')
            return result
        with patch.object(p, 'git', side_effect=edit):
            with self.assertRaisesRegex(p.PublishError, 'changed'):
                p.publish(self.root)
        self.assertEqual(p.head(self.remote, 'main'), self.initial)
        self.assert_preserved()

    def test_readback_failure_keeps_pending_receipt(self):
        self.accept()
        (self.root / 'app.py').write_text('VALUE = 2\n')
        with patch.object(p, 'verify_snapshot', side_effect=p.PublishError('simulated readback failure')):
            with self.assertRaises(p.PublishError):
                p.publish(self.root)
        state = p.read_state(self.root)
        self.assertEqual(state['confirmed'], self.initial)
        self.assertEqual(state['pending'], p.head(self.remote, 'main'))
        self.assert_preserved()
        self.assertEqual(p.publish(self.root), state['pending'])
        self.assert_preserved()

    def test_replaced_lock_symlink_preserves_external_owner(self):
        external = self.base / 'external'
        external.mkdir()
        victim = external / 'owner.json'
        victim.write_text('unrelated owner')
        probe = self.base / 'symlink-capability-probe'
        try:
            probe.symlink_to(external, target_is_directory=True)
        except OSError as error:
            self.skipTest('OS does not permit directory symlinks: ' + str(error))
        probe.unlink()
        def replace(root):
            lock = root / p.LOCK_NAME
            lock.rename(root / 'preserved-own-lock')
            lock.symlink_to(external, target_is_directory=True)
            raise p.PublishError('simulated failure after lock replacement')
        with patch.object(p, 'read_state', side_effect=replace):
            with self.assertRaises(p.PublishError):
                p.publish(self.root, self.initial)
        self.assertEqual(victim.read_text(), 'unrelated owner')
        self.assertTrue((self.root / p.LOCK_NAME).is_symlink())

    def test_replaced_regular_lock_preserves_new_owner(self):
        def replace(root):
            lock = root / p.LOCK_NAME
            lock.rename(root / 'preserved-own-lock')
            lock.mkdir()
            (lock / 'owner.json').write_text('new owner')
            raise p.PublishError('simulated failure after lock replacement')
        with patch.object(p, 'read_state', side_effect=replace):
            with self.assertRaises(p.PublishError):
                p.publish(self.root, self.initial)
        self.assertEqual((self.root / p.LOCK_NAME / 'owner.json').read_text(), 'new owner')

    def test_existing_lock_is_not_removed(self):
        lock = self.root / p.LOCK_NAME
        lock.mkdir()
        (lock / 'owner.json').write_text('existing owner')
        with self.assertRaises(p.PublishError):
            p.publish(self.root, self.initial)
        self.assertEqual((lock / 'owner.json').read_text(), 'existing owner')
        self.assertEqual(self.created, [])

    def test_linked_receipt_is_rejected(self):
        elsewhere = self.base / 'receipt'
        elsewhere.write_text('keep me')
        try:
            (self.root / p.STATE_NAME).symlink_to(elsewhere)
        except OSError as error:
            self.skipTest('OS does not permit file symlinks: ' + str(error))
        with self.assertRaises(p.PublishError):
            p.publish(self.root, self.initial)
        self.assertEqual(elsewhere.read_text(), 'keep me')
        self.assert_preserved()

    def test_secret_stops_before_network_or_state(self):
        (self.root / 'app.py').write_text('password = "real-secret"\n')
        with self.assertRaises(p.PublishError), patch.object(p, 'git') as mocked:
            p.publish(self.root, self.initial)
        mocked.assert_not_called()
        self.assert_preserved()

if __name__ == '__main__':
    unittest.main()
