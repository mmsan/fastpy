"""Registered physical Python entries and protected, receipt-verified promotion."""
import base64
import os
from pathlib import Path
import threading
import uuid

from utils.script_identity import ScriptIdentityError, base62_script_id
from utils.script_identity_source import inspect_python_identity, plan_missing_python_identity
from utils.script_source_snapshot import functional_files, protected_source, MAX_INVENTORY_BYTES


class PythonScriptIdentityResolver:
    def __init__(self, project_root, rpc, reader=protected_source, scanner=functional_files):
        self.project_root = os.path.abspath(os.fspath(project_root))
        self._rpc, self._reader, self._scanner = rpc, reader, scanner
        self._entries = {}
        self._lock = threading.RLock()

    @staticmethod
    def _reject(code='FAST_SCRIPT_IDENTITY_SOURCE_CHANGED'):
        raise ScriptIdentityError(code, 'The protected Python script identity could not be verified.')

    def _inventory(self):
        paths = self._scanner(self.project_root)
        total, result, owners = 0, {}, {}
        for path in paths:
            with self._reader(path, self.project_root) as snapshot:
                total += len(snapshot.source)
                if total > MAX_INVENTORY_BYTES:
                    self._reject()
                metadata = inspect_python_identity(snapshot.source)
                script_id = metadata['scriptId']
                if script_id is not None and script_id in owners:
                    self._reject('FAST_SCRIPT_IDENTITY_DUPLICATE')
                if script_id is not None:
                    owners[script_id] = path
                result[os.path.normcase(path)] = (snapshot, metadata)
        if {os.path.normcase(path) for path in self._scanner(self.project_root)} != set(result):
            self._reject()
        return result

    def observe_entry(self, file_path):
        path = os.path.abspath(os.fspath(file_path))
        if not self._lock.acquire(timeout=10):
            self._reject('FAST_SCRIPT_IDENTITY_SESSION_UNAVAILABLE')
        try:
            row = self._inventory().get(os.path.normcase(path))
            if row is None:
                self._reject()
            snapshot, metadata = row
            prior = self._entries.get(os.path.normcase(path))
            if prior is None or prior['snapshot'] != snapshot:
                prior = {'registration': uuid.uuid4().hex, 'snapshot': snapshot, 'pending': None, 'confirmed': None}
                self._entries[os.path.normcase(path)] = prior
            return {'kind': 'script', 'language': 'python', 'entryFile': snapshot.path,
                    'scriptId': metadata['scriptId'], 'sourceId': metadata['sourceId'],
                    'sourceRegistration': prior['registration']}
        finally:
            self._lock.release()

    def assert_entry(self, identity):
        if not self._lock.acquire(timeout=10):
            self._reject('FAST_SCRIPT_IDENTITY_SESSION_UNAVAILABLE')
        try:
            key = os.path.normcase(identity['entryFile'])
            entry, current = self._entries.get(key), self._inventory().get(key)
            if (entry is None or current is None or identity.get('sourceRegistration') != entry['registration'] or
                    entry['snapshot'] != current[0] or current[1]['scriptId'] != identity['scriptId']):
                self._reject()
        finally:
            self._lock.release()

    def _target(self, snapshot):
        relative = Path(snapshot.path).relative_to(self.project_root).as_posix()
        return {'relativePath': relative, 'sourceSha256': snapshot.sha256,
                'sourceBase64': base64.b64encode(snapshot.source).decode('ascii'), 'sourceFileId': snapshot.file_id}

    def __call__(self, identity):
        if not self._lock.acquire(timeout=10):
            self._reject('FAST_SCRIPT_IDENTITY_SESSION_UNAVAILABLE')
        try:
            key = os.path.normcase(identity['entryFile'])
            entry = self._entries.get(key)
            if entry is None or identity.get('sourceRegistration') != entry['registration']:
                self._reject()
            row = self._inventory().get(key)
            if row is None:
                self._reject()
            current, metadata = row
            before = entry['snapshot']
            if current.object_id != before.object_id or current.file_id != before.file_id:
                self._reject()
            pending = entry['pending']
            if pending is None:
                if current.source != before.source or metadata['scriptId'] is not None:
                    self._reject()
                pending = plan_missing_python_identity(before.source, base62_script_id(uuid.uuid4().hex))
                entry['pending'] = pending
            after = before.source[:pending['offset']] + pending['bytes'] + before.source[pending['offset']:]
            if current.source == before.source:
                operation = 'assignMissingPythonScriptIdentity'
                edit = {name: pending[name] for name in ('offset', 'text', 'newId', 'newToken')}
            elif current.source == after and metadata['scriptId'] == pending['newId'] and metadata['sourceId'] == pending['newToken']:
                # A previous commit may have lost its reply. Require a new admitted Host readback.
                operation, edit = 'verifyPythonScriptIdentity', None
            else:
                self._reject()
            reply = self._rpc(operation, self._target(current), edit)
            if not isinstance(reply, dict) or reply.get('ok') is not True:
                code = reply.get('error', {}).get('code', 'IDENTITY_WRITE_OUTCOME_UNKNOWN') if isinstance(reply, dict) else 'IDENTITY_WRITE_OUTCOME_UNKNOWN'
                self._reject('FAST_SCRIPT_' + code)
            receipt = reply.get('result')
            if not isinstance(receipt, dict) or receipt.get('committed') is not True:
                self._reject('FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED')
            with self._reader(before.path, self.project_root) as verified:
                expected = {'id': pending['newId'], 'sourceId': pending['newToken'], 'relativePath': self._target(before)['relativePath'],
                            'sourceSha256': pending['resultSha256'], 'sourceFileId': before.file_id}
                if (verified.object_id != before.object_id or verified.file_id != before.file_id or verified.source != after or
                        any(receipt.get(name) != value for name, value in expected.items())):
                    self._reject('FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED')
                inventory = self._inventory()
                actual = inventory.get(key)
                if actual is None or actual[0] != verified or actual[1]['scriptId'] != pending['newId']:
                    self._reject('FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED')
                # Keep the verified ID after subsequent storage failure; never propose another token.
                entry['confirmed'] = dict(receipt)
                return dict(receipt)
        finally:
            self._lock.release()


class PythonIdentityRpc:
    def __init__(self, transport, auth):
        self._transport, self._auth = transport, auth

    def __call__(self, operation, target, edit):
        import time
        session = self._auth.identity_session(timeout=2)
        if session is None:
            PythonScriptIdentityResolver._reject('FAST_SCRIPT_IDENTITY_SESSION_UNAVAILABLE')
        metadata, credential, generation = session
        request_id = uuid.uuid4().hex
        request = {'version': 1, 'operation': operation, 'requestId': request_id, 'credential': credential,
                   'generation': generation, 'authorizationExpiresAt': int(time.time() * 1000) + 8000, 'target': target, 'edit': edit}
        reply = self._transport(request, metadata, 8)
        if self._auth.identity_session(timeout=0) != session:
            PythonScriptIdentityResolver._reject('FAST_SCRIPT_IDENTITY_SESSION_UNAVAILABLE')
        if not isinstance(reply, dict):
            PythonScriptIdentityResolver._reject('FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED')
        if reply.get('ok') is True and (reply.get('version') != 1 or reply.get('requestId') != request_id or reply.get('generation') != generation):
            PythonScriptIdentityResolver._reject('FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED')
        return reply
