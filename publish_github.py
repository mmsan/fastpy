"""Publish the root source safely through a disposable Git snapshot."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import uuid

TARGET = "https://github.com/mmsan/fastpy.git"
BRANCH = "main"
MARKER = "FastPy clean publication v1"
PRIVATE_PARTS = {".git", ".github-publish", ".venv", "venv", ".aws", ".ssh", "__pycache__", "node_modules", "notes", "backups", "build", "dist"}
PRIVATE_SUFFIXES = {".wav", ".stackdump", ".db", ".sqlite", ".sqlite3", ".pem", ".key", ".pfx", ".bak", ".zip", ".exe", ".dll"}
CREDENTIAL_NAME = re.compile(r"(?i)(?:password|passwd|pwd|api[_-]?key|secret[_-]?key|client[_-]?secret|(?:access|auth|service|session)[_-]?token|credential|secret|token|app_id)$")
PATTERNS = [
    rb"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----",
    rb"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{30,})\b",
    rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[0-9A-Za-z_-]{30,}\b",
    rb"\b(?:sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{12,})\b",
    rb"(?i)\b(?:https?|mysql|postgres(?:ql)?|redis|mongodb(?:\+srv)?)://[^\s/@:]+:[^\s/@]+@",
]
SYNTHETIC_VALUES = {"isolated-python-test-token", "rotated-isolated-token"}


class PublishError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise PublishError(message)


def safe_path(value):
    require(isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_./-]+", value)), "Invalid publication path")
    path = PurePosixPath(value)
    require(not path.is_absolute() and str(path) == value and all(p not in {".", ".."} and not p.endswith(".") for p in path.parts), "Invalid publication path")
    require(not any(p.lower() in PRIVATE_PARTS or p.lower().startswith(".env") for p in path.parts), "Private directory is not publishable")
    require(path.suffix.lower() not in PRIVATE_SUFFIXES, "Private artifact is not publishable")
    return path


def physical_file(root, relative):
    path = root.joinpath(*safe_path(relative).parts)
    require(path.resolve().is_relative_to(root.resolve()), "Source path escapes the project")
    for part in (path, *path.parents):
        if part == root:
            break
        require(not part.is_symlink() and not getattr(part.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400, "Linked publication path: " + relative)
    return path


def literal_credential(path, name, node):
    if CREDENTIAL_NAME.search(str(name)) and isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and node.value:
        allowed = path == "test/test_open_service_auth.py" and node.value in SYNTHETIC_VALUES
        require(allowed, "Credential literal detected: " + path)


def scan_data(path, data):
    require(len(data) <= 2_000_000 and b"\x00" not in data, "Unreviewed binary or oversized file: " + path)
    require(not any(re.search(pattern, data) for pattern in PATTERNS), "Secret pattern detected: " + path)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise PublishError("Non-UTF-8 publication file: " + path) from None
    if path.endswith((".yml", ".yaml")):
        for line in text.splitlines():
            match = re.match(r"\s*([\w-]+):\s*(.*?)\s*(?:#.*)?$", line)
            if match and CREDENTIAL_NAME.search(match[1]):
                require(match[2] in {"", "''", '""', "null", "~"}, "Credential configuration detected: " + path)
    if path.endswith(".py"):
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError:
            raise PublishError("Python syntax error: " + path) from None
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    name = target.id if isinstance(target, ast.Name) else target.attr if isinstance(target, ast.Attribute) else target.slice.value if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant) else ""
                    literal_credential(path, name, node.value)
            if isinstance(node, ast.keyword):
                literal_credential(path, node.arg, node.value)
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant):
                        literal_credential(path, key.value, value)


def build_snapshot(root):
    policy_path = physical_file(root, "publish-files.json")
    mapping = json.loads(policy_path.read_text(encoding="utf-8"))
    require(isinstance(mapping, dict) and len(mapping) == len({p.lower() for p in mapping}), "Invalid publication manifest")
    require(mapping.get("config.yml") == "config.example.yml" and mapping.get("api/mysql_batch.py") == "publish-examples/mysql_batch.py", "Private configuration overrides are required")
    files, inputs = {}, {}
    for destination, source in mapping.items():
        safe_path(destination)
        if source is None:
            continue
        require(source != "config.yml", "The real config.yml must never be a publication input")
        path = physical_file(root, source)
        before = path.stat()
        data = path.read_bytes()
        after = path.stat()
        require((before.st_size, before.st_mtime_ns, before.st_ino) == (after.st_size, after.st_mtime_ns, after.st_ino), "Source changed while reading: " + source)
        scan_data(destination, data)
        files[destination] = data
        inputs[source] = hashlib.sha256(data).digest()
    require(MARKER.encode() in files.get("PUBLISHING.md", b""), "Clean publication marker is missing")
    require(files.get("publish-files.json") == policy_path.read_bytes(), "Publication manifest must publish itself verbatim")
    assert_unchanged(root, inputs)
    return mapping, files, inputs


def assert_unchanged(root, inputs):
    for name, digest in inputs.items():
        require(hashlib.sha256(physical_file(root, name).read_bytes()).digest() == digest, "Source changed during publication: " + name)


def git(repo, *args, allow_failure=False):
    redirects = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}
    env = {key: value for key, value in os.environ.items() if key not in redirects}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never", "GIT_OPTIONAL_LOCKS": "0"})
    result = subprocess.run(["git", "-C", str(repo), "-c", "credential.interactive=false", "-c", "http.sslVerify=true", *args], env=env, capture_output=True, timeout=90)
    require(allow_failure or result.returncode == 0, "Git operation failed: " + args[0] + "; publication stopped without a force push")
    return result


def head(repo, ref="HEAD"):
    result = git(repo, "rev-parse", "--verify", ref, allow_failure=True)
    return result.stdout.decode().strip() if result.returncode == 0 else None


def scan_history(repo, allowed_paths):
    roots = git(repo, "rev-list", "--max-parents=0", "--all").stdout.splitlines()
    require(len(roots) <= 1, "Multiple history roots; refusing a history migration")
    for root in roots:
        marker = git(repo, "show", root.decode() + ":PUBLISHING.md", allow_failure=True)
        require(marker.returncode == 0 and MARKER.encode() in marker.stdout, "History is not an independent clean publication")
    checked = set()
    for commit in git(repo, "rev-list", "--all").stdout.decode().splitlines():
        for row in git(repo, "ls-tree", "-rz", commit).stdout.split(b"\0"):
            if not row:
                continue
            metadata, path = row.split(b"\t", 1)
            mode, kind, oid = metadata.decode().split()
            path = path.decode("utf-8")
            require(mode == "100644" and kind == "blob" and path in allowed_paths, "Unapproved history entry: " + path)
            if (oid, path) not in checked:
                scan_data(path, git(repo, "cat-file", "blob", oid).stdout)
                checked.add((oid, path))


STATE_NAME = ".fastpy-publish-state.json"
LOCK_NAME = ".fastpy-publish.lock"
PRIVATE_PARTS.update({STATE_NAME, LOCK_NAME})


def local_control_path(root, name):
    path = root / name
    require(not path.is_symlink(), "Linked publication control path")
    if path.exists():
        require(not getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400,
                "Linked publication control path")
    return path


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def read_state(root):
    path = local_control_path(root, STATE_NAME)
    if not path.exists():
        return None
    require(path.is_file() and path.stat().st_size < 4096, "Invalid publication receipt")
    state = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(state, dict) and set(state) == {"format", "target", "branch", "confirmed", "pending"}
            and state["format"] == 1 and state["target"] == TARGET and state["branch"] == BRANCH
            and valid_sha(state["confirmed"]) and (state["pending"] is None or valid_sha(state["pending"])),
            "Invalid publication receipt; no source or history was changed")
    return state


def save_state(root, state):
    path = local_control_path(root, STATE_NAME)
    # A same-directory exclusive temporary file makes receipt replacement atomic.
    fd, temporary = tempfile.mkstemp(prefix=".fastpy-publish-receipt-", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def remote_tip(repo):
    rows = git(repo, "ls-remote", "--heads", "origin", "refs/heads/" + BRANCH).stdout.decode().splitlines()
    require(len(rows) == 1, "Expected existing GitHub main branch; publication stopped")
    fields = rows[0].split()
    require(len(fields) == 2 and valid_sha(fields[0]) and fields[1] == "refs/heads/" + BRANCH,
            "Unexpected remote branch response")
    return fields[0]


def verify_snapshot(repo, ref, files):
    actual = {}
    for row in git(repo, "ls-tree", "-rz", ref).stdout.split(b"\0"):
        if row:
            metadata, path = row.split(b"\t", 1)
            actual[path.decode("utf-8")] = git(repo, "cat-file", "blob", metadata.decode().split()[2]).stdout
    require(actual == files, "Remote file readback differs from the approved snapshot")


def lock_identity(lock):
    require(not lock.is_symlink(), "Publication lock was replaced")
    stat = lock.stat(follow_symlinks=False)
    require(lock.is_dir() and not getattr(stat, "st_file_attributes", 0) & 0x400,
            "Publication lock was replaced")
    return stat.st_dev, stat.st_ino


def owns_lock(lock, identity, token):
    try:
        if lock_identity(lock) != identity:
            return False
        owner = lock / "owner.json"
        if not owner.exists():
            return not any(lock.iterdir())
        if owner.is_symlink() or not owner.is_file() or owner.stat().st_size > 4096:
            return False
        if getattr(owner.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400:
            return False
        return json.loads(owner.read_text(encoding="utf-8")).get("owner") == token
    except (OSError, ValueError, AttributeError, PublishError):
        return False


def publish(root, accept_remote=None):
    mapping, files, inputs = build_snapshot(root)
    lock = local_control_path(root, LOCK_NAME)
    try:
        lock.mkdir()
    except FileExistsError:
        raise PublishError("Another publication is active, or an interrupted lock needs manual review: " + LOCK_NAME) from None
    identity = lock_identity(lock)
    token = uuid.uuid4().hex
    temporary = None
    try:
        state = read_state(root)
        require(state is not None or accept_remote is not None,
                "Publication receipt is missing. Verify source/remote alignment, then run --accept-remote FULL_SHA once")
        # Never use root's .git, legacy .github-publish/repo, or their history.
        with tempfile.TemporaryDirectory(prefix="fastpy-publish-", dir=Path(tempfile.gettempdir()).resolve()) as temporary:
            repo = Path(temporary)
            require(owns_lock(lock, identity, token), "Publication lock ownership changed")
            (lock / "owner.json").write_text(json.dumps({"owner": token, "pid": os.getpid(), "temporary": temporary}) + "\n", encoding="utf-8")
            git(repo, "init", "--template=", "-b", BRANCH)
            git(repo, "remote", "add", "origin", TARGET)
            git(repo, "config", "user.name", "mmsan")
            git(repo, "config", "user.email", "17869696+mmsan@users.noreply.github.com")
            git(repo, "config", "core.autocrlf", "false")
            require(repo.resolve() == repo.absolute() and (repo / ".git").resolve() == repo / ".git", "Linked publication Git storage")
            require((repo / ".git").is_dir() and not any((repo / name).exists() for name in
                    [".git/objects/info/alternates", ".git/info/grafts", ".git/shallow"]),
                    "Publication repo must have independent Git storage")
            require(Path(git(repo, "rev-parse", "--show-toplevel").stdout.decode().strip()).resolve() == repo.resolve(),
                    "Unexpected publication Git directory")
            require(not git(repo, "for-each-ref", "--format=%(refname)", "refs/replace").stdout,
                    "Replacement history is not publishable")
            require(git(repo, "remote").stdout.decode().split() == ["origin"] and
                    git(repo, "remote", "get-url", "--push", "origin").stdout.decode().strip() == TARGET,
                    "Unexpected publication destination")
            git(repo, "fetch", "--no-tags", "origin", "refs/heads/" + BRANCH + ":refs/remotes/origin/" + BRANCH)
            remote = head(repo, "refs/remotes/origin/" + BRANCH)
            require(valid_sha(remote), "Expected existing GitHub main branch")
            scan_history(repo, set(mapping))
            if accept_remote is not None:
                require(valid_sha(accept_remote) and remote == accept_remote and remote_tip(repo) == remote,
                        "Remote differs from the explicitly accepted SHA; receipt was not changed")
                assert_unchanged(root, inputs)
                require(owns_lock(lock, identity, token), "Publication lock ownership changed")
                save_state(root, {"format": 1, "target": TARGET, "branch": BRANCH, "confirmed": remote, "pending": None})
                print("Recorded reconciled source baseline " + remote + "; no commit or push")
                return remote
            if state["pending"] is not None and remote == state["pending"]:
                # The exact candidate was accepted despite an interrupted response.
                state.update(confirmed=remote, pending=None)
            require(remote == state["confirmed"],
                    "GitHub changed since the confirmed source baseline. Reconcile changes into root, then explicitly --accept-remote FULL_SHA")
            git(repo, "checkout", "-B", BRANCH, remote)
            removed = []
            for tracked in git(repo, "ls-files", "-z").stdout.split(b"\0"):
                if tracked:
                    name = tracked.decode("utf-8")
                    require(name in mapping, "Unapproved tracked publication file: " + name)
                    if name not in files:
                        physical_file(repo, name).unlink()
                        removed.append(name)
            for name, data in files.items():
                target = repo.joinpath(*safe_path(name).parts)
                require(target.resolve().is_relative_to(repo.resolve()), "Publication destination escapes its repo")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            assert_unchanged(root, inputs)
            git(repo, "add", "--", *sorted(set(files) | set(removed)))
            if git(repo, "diff", "--cached", "--quiet", allow_failure=True).returncode:
                git(repo, "commit", "-m", "Publish clean FastPy source")
            scan_history(repo, set(mapping))
            assert_unchanged(root, inputs)
            sha = head(repo)
            require(remote_tip(repo) == remote, "GitHub changed during publication; no push was attempted")
            state["pending"] = sha
            require(owns_lock(lock, identity, token), "Publication lock ownership changed")
            save_state(root, state)
            # Non-force push also rejects a race after the explicit remote check.
            require(owns_lock(lock, identity, token), "Publication lock ownership changed")
            git(repo, "push", "--no-follow-tags", "origin", "HEAD:refs/heads/" + BRANCH)
            require(remote_tip(repo) == sha, "Push outcome needs review; receipt preserves the pending SHA")
            git(repo, "fetch", "--no-tags", "origin", "refs/heads/" + BRANCH + ":refs/remotes/origin/" + BRANCH)
            require(head(repo, "refs/remotes/origin/" + BRANCH) == sha, "Remote advanced during readback; review before retrying")
            verify_snapshot(repo, "refs/remotes/origin/" + BRANCH, files)
            state.update(confirmed=sha, pending=None)
            require(owns_lock(lock, identity, token), "Publication lock ownership changed")
            save_state(root, state)
            print(TARGET + " " + BRANCH + " " + sha + " (" + str(len(files)) + " files verified; temporary checkout removed on exit)")
            return sha
    finally:
        if not owns_lock(lock, identity, token):
            print("Publication lock ownership changed; replacement lock was not removed", file=sys.stderr)
        elif temporary is not None and Path(temporary).exists():
            print("Temporary checkout cleanup was interrupted; keep the lock for manual recovery: " + str(lock), file=sys.stderr)
        else:
            owner = lock / "owner.json"
            if owner.exists():
                owner.unlink()
            lock.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="scan the proposed snapshot without creating a repo or using the network")
    group.add_argument("--accept-remote", metavar="FULL_SHA", help="record an explicitly reconciled remote baseline without committing or pushing")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    try:
        if args.check:
            _, files, _ = build_snapshot(root)
            print("Clean publication check passed: " + str(len(files)) + " files")
        else:
            publish(root, args.accept_remote)
        return 0
    except (PublishError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print("ERROR: " + (str(error) if isinstance(error, PublishError) else type(error).__name__ + "; publication stopped"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

