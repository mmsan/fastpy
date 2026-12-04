"""Synthetic publication checks; temporary local Git repos, no GitHub requests."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("publisher", ROOT / "publish_github.py")
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="fastpy-publish-synthetic-")
        self.root = Path(self.temp.name) / "source"
        self.root.mkdir()
        self.env = patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})
        self.env.start()
        self.mapping = {
            "PUBLISHING.md": "PUBLISHING.md", "publish-files.json": "publish-files.json",
            "config.yml": "config.example.yml", "api/mysql_batch.py": "publish-examples/mysql_batch.py",
            "app.py": "app.py",
        }
        self.write("PUBLISHING.md", publisher.MARKER + "\n")
        self.write("config.example.yml", "API_KEY: ''\nSECRET_KEY: ''\n")
        self.write("config.yml", "private local configuration must not be read or copied\n")
        self.write("publish-examples/mysql_batch.py", "def run_sql():\n    pass\n")
        self.write("api/mysql_batch.py", "private local connection must not be read or copied\n")
        self.write("app.py", "value = 1\n")
        self.save_mapping()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def save_mapping(self):
        self.write("publish-files.json", json.dumps(self.mapping))

    def remote(self):
        path = Path(self.temp.name) / "remote.git"
        path.mkdir()
        publisher.git(path, "init", "--bare", "-b", "main")
        return path

    def initialize(self, remote):
        seed = Path(self.temp.name) / "seed"
        seed.mkdir()
        publisher.git(seed, "init", "-b", "main")
        publisher.git(seed, "config", "user.name", "Synthetic")
        publisher.git(seed, "config", "user.email", "synthetic@example.invalid")
        _, files, _ = publisher.build_snapshot(self.root)
        for name, data in files.items():
            target = seed / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        publisher.git(seed, "add", ".")
        publisher.git(seed, "commit", "-m", "Synthetic clean baseline")
        publisher.git(seed, "remote", "add", "origin", str(remote))
        publisher.git(seed, "push", "origin", "main")
        return publisher.publish(self.root, publisher.head(seed))

    def test_snapshot_uses_only_safe_examples_and_detects_parallel_edits(self):
        _, files, inputs = publisher.build_snapshot(self.root)
        self.assertEqual(files["config.yml"], (self.root / "config.example.yml").read_bytes())
        self.assertEqual(files["api/mysql_batch.py"], (self.root / "publish-examples/mysql_batch.py").read_bytes())
        self.assertNotIn("config.yml", inputs)
        self.assertNotIn("api/mysql_batch.py", inputs)
        self.write("app.py", "value = 2\n")
        with self.assertRaisesRegex(publisher.PublishError, "changed"):
            publisher.assert_unchanged(self.root, inputs)

    def test_private_paths_real_config_and_linked_files_are_rejected(self):
        for path in ["../config.yml", ".git/config", ".venv/a.py", "notes/a.py", "local.sqlite", "test.wav"]:
            with self.subTest(path=path), self.assertRaises(publisher.PublishError):
                publisher.safe_path(path)
        self.mapping["config.yml"] = "config.yml"
        self.save_mapping()
        with self.assertRaises(publisher.PublishError):
            publisher.build_snapshot(self.root)
        with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(publisher.PublishError):
            publisher.physical_file(self.root, "app.py")

    def test_credential_scanner_rejects_secrets_and_has_a_narrow_synthetic_exception(self):
        examples = [
            ("app.py", ('api_' + 'key = "not-for-publication"\n').encode()),
            ("example.yml", ('SECRET_' + 'KEY: not-for-publication\n').encode()),
            ("app.py", ('value = "' + 'ghp' + '_' + 'A' * 36 + '"\n').encode()),
        ]
        for path, data in examples:
            with self.subTest(path=path), self.assertRaises(publisher.PublishError):
                publisher.scan_data(path, data)
        fixture = ('token' + ' = "isolated-python-test-token"\n').encode()
        publisher.scan_data("test/test_open_service_auth.py", fixture)
        with self.assertRaises(publisher.PublishError):
            publisher.scan_data("app.py", fixture)

    def test_publish_has_its_own_root_and_never_uploads_private_local_inputs(self):
        remote = self.remote()
        with patch.object(publisher, "TARGET", str(remote)):
            sha = self.initialize(remote)
            self.assertEqual(publisher.head(remote, "refs/heads/main"), sha)
            self.assertEqual(len(publisher.git(remote, "rev-list", "--max-parents=0", "main").stdout.splitlines()), 1)
            self.assertEqual(publisher.git(remote, "show", "main:config.yml").stdout, (self.root / "config.example.yml").read_bytes())
            self.assertFalse((self.root / ".git").exists())
            self.assertEqual(publisher.publish(self.root), sha)

    def test_new_mirror_can_use_existing_clean_history_and_publish_deliberate_deletion(self):
        remote = self.remote()
        with patch.object(publisher, "TARGET", str(remote)):
            first = self.initialize(remote)
            fresh = Path(self.temp.name) / "fresh-source"
            fresh.mkdir()
            for relative in set(self.mapping.values()):
                target = fresh / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((self.root / relative).read_bytes())
            self.assertEqual(publisher.publish(fresh, first), first)
            self.assertEqual(publisher.publish(fresh), first)
            self.mapping["app.py"] = None
            (fresh / "publish-files.json").write_text(json.dumps(self.mapping), encoding="utf-8")
            (fresh / "app.py").unlink()
            deleted = publisher.publish(fresh)
            self.assertNotEqual(first, deleted)
            self.assertEqual(publisher.publish(fresh), deleted)
            self.assertNotIn(b"app.py", publisher.git(remote, "ls-tree", "-r", "--name-only", "main").stdout.splitlines())

    def test_remote_advance_stops_without_overwriting_source_or_force_pushing(self):
        remote = self.remote()
        with patch.object(publisher, "TARGET", str(remote)):
            first = self.initialize(remote)
            other = Path(self.temp.name) / "cloud"
            other.mkdir()
            publisher.git(other, "clone", str(remote), ".")
            publisher.git(other, "config", "user.name", "Synthetic")
            publisher.git(other, "config", "user.email", "synthetic@example.invalid")
            (other / "app.py").write_text("value = 3\n", encoding="utf-8")
            publisher.git(other, "add", "--", "app.py")
            publisher.git(other, "commit", "-m", "Synthetic cloud change")
            publisher.git(other, "push", "origin", "main")
            cloud = publisher.head(remote, "main")
            with self.assertRaisesRegex(publisher.PublishError, "GitHub changed"):
                publisher.publish(self.root)
            self.assertNotEqual(first, cloud)
            self.assertEqual(publisher.head(remote, "main"), cloud)
            self.assertEqual((self.root / "app.py").read_text(), "value = 1\n")

    def test_secret_in_an_older_commit_is_stopped_even_after_removal(self):
        remote = self.remote()
        with patch.object(publisher, "TARGET", str(remote)):
            first = self.initialize(remote)
            repo = Path(self.temp.name) / "seed"
            (repo / "app.py").write_text('api_' + 'key = "not-for-publication"\n', encoding="utf-8")
            publisher.git(repo, "add", "--", "app.py")
            publisher.git(repo, "commit", "-m", "Synthetic bad historical content")
            (repo / "app.py").write_text("value = 1\n", encoding="utf-8")
            publisher.git(repo, "add", "--", "app.py")
            publisher.git(repo, "commit", "-m", "Synthetic current cleanup")
            publisher.git(repo, "push", "origin", "main")
            bad_tip = publisher.head(repo)
            with self.assertRaisesRegex(publisher.PublishError, "Credential literal"):
                publisher.publish(self.root)
            self.assertEqual(publisher.head(remote, "main"), bad_tip)


if __name__ == "__main__":
    unittest.main()
