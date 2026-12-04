"""Acquire revocable host capabilities through the Python path admission pipe."""
import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import weakref

_kernel = ctypes.WinDLL('kernel32', use_last_error=True)
_advapi = ctypes.WinDLL('advapi32', use_last_error=True)
_kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
_kernel.CreateFileW.restype = wintypes.HANDLE
_kernel.PeekNamedPipe.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD))
_kernel.ReadFile.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
_kernel.WriteFile.argtypes = _kernel.ReadFile.argtypes
_kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
_advapi.GetUserNameW.argtypes = (wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
_kernel.PeekNamedPipe.restype = wintypes.BOOL
_kernel.ReadFile.restype = wintypes.BOOL
_kernel.WriteFile.restype = wintypes.BOOL
_kernel.CloseHandle.restype = wintypes.BOOL
_advapi.GetUserNameW.restype = wintypes.BOOL


def _username():
    """Read the actual Windows account without inherited environment variables."""
    size = wintypes.DWORD(257)
    buffer = ctypes.create_unicode_buffer(size.value)
    if not _advapi.GetUserNameW(buffer, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value


def _peek(handle):
    """Check pipe availability or raise on disconnection."""
    available = wintypes.DWORD()
    if not _kernel.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return available.value


def _read(handle, count):
    """Read only bytes already reported available by the pipe."""
    buffer = ctypes.create_string_buffer(count)
    read = wintypes.DWORD()
    if not _kernel.ReadFile(handle, buffer, count, ctypes.byref(read), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.raw[:read.value]


def _pipe_name():
    """Derive the host pipe from the actual entry path and Windows account."""
    entry = os.path.realpath(os.path.abspath(sys.argv[0])).lower()
    identity = entry + '\n' + _username().lower()
    return r'\\.\pipe\FastGoTo.PythonPath.v2.' + hashlib.sha256(identity.encode('utf-8')).hexdigest()


def _capability(value):
    """Accept only canonical base64 encodings of 32-byte capabilities."""
    if not isinstance(value, str):
        return False
    try:
        decoded = base64.b64decode(value, validate=True)
        return len(decoded) == 32 and base64.b64encode(decoded).decode('ascii') == value
    except (ValueError, TypeError):
        return False


class OpenServiceAuth:
    """Maintain one bounded polling worker and notify RPC streams on revocation."""

    def __init__(self):
        """Consume isolated-test credentials or select path-based admission."""
        self._token = os.environ.pop('FAST_OPEN_SERVICE_TOKEN', None)
        self._credential = None
        self._host_port = 0
        self._legacy = bool(self._token)
        self._pipe = os.environ.pop('FAST_PYTHON_SERVICE_PIPE', None) or (None if self._legacy else _pipe_name())
        self._condition = threading.Condition()
        self._listeners = set()
        self._worker = None
        self._connected_before = False

    def metadata(self, timeout=2):
        """Wait a bounded interval and return the current admitted RPC metadata."""
        deadline = time.monotonic() + timeout
        with self._condition:
            if not self._legacy and self._worker is None:
                self._worker = threading.Thread(target=self._run, daemon=True, name='FastPythonAuth')
                self._worker.start()
            while not self._token:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
            return (('x-fast-open-token', self._token),)

    def connection(self, timeout=2, expected_metadata=None):
        """Capture the current capability and Host port from the same admitted pipe session."""
        if self.metadata(timeout) is None:
            return None
        with self._condition:
            if not self._token or (not self._legacy and not self._host_port):
                return None
            metadata = (('x-fast-open-token', self._token),)
            if expected_metadata is not None and metadata != expected_metadata:
                return None
            return metadata, None if self._legacy else self._host_port

    def identity_session(self, timeout=2):
        """Return the current independent admission atomically; test tokens grant no writer."""
        if self.metadata(timeout) is None:
            return None
        with self._condition:
            if self._legacy or not self._token or not self._credential:
                return None
            return ((('x-fast-open-token', self._token),), self._credential,
                    hashlib.sha256(self._credential.encode('utf-8')).hexdigest())

    def subscribe(self, listener):
        """Register a session-change callback and return its removal function."""
        reference = weakref.WeakMethod(listener) if getattr(listener, '__self__', None) is not None else lambda: listener
        with self._condition:
            self._listeners.add(reference)
        def remove():
            """Release a session-change callback."""
            with self._condition:
                self._listeners.discard(reference)
        return remove

    def _set_token(self, token, credential=None, host_port=0):
        """Atomically publish availability, then cancel obsolete RPC streams."""
        with self._condition:
            if self._token == token and self._credential == credential and self._host_port == (host_port if token else 0):
                return
            self._token = token
            self._credential = credential if token else None
            self._host_port = host_port if token else 0
            listeners = tuple(self._listeners)
            self._condition.notify_all()
        for reference in listeners:
            listener = reference()
            if listener is None:
                with self._condition:
                    self._listeners.discard(reference)
                continue
            try:
                listener()
            except Exception:
                pass

    def _read_line(self, handle, deadline):
        """Read one bounded line without leaving blocked pipe-read workers."""
        data = bytearray()
        while time.monotonic() < deadline:
            available = _peek(handle)
            if available:
                data.extend(_read(handle, min(available, 8193)))
                if len(data) > 8192:
                    raise ValueError('Oversized authentication reply')
                if b'\n' in data:
                    if not data.endswith(b'\n') or data.count(b'\n') != 1:
                        raise ValueError('Unexpected authentication data')
                    return json.loads(data[:-1].decode('utf-8'))
            else:
                time.sleep(.02)
        raise TimeoutError('Authentication handshake timed out')

    def _send(self, handle, value):
        """Write a bounded newline-delimited protocol record."""
        data = (json.dumps(value, separators=(',', ':')) + '\n').encode('utf-8')
        written = wintypes.DWORD()
        if not _kernel.WriteFile(handle, data, len(data), ctypes.byref(written), None) or written.value != len(data):
            raise ctypes.WinError(ctypes.get_last_error())

    def _handshake(self, handle):
        """Expose a capability only after the host confirms the acknowledgement."""
        nonce = secrets.token_hex(32)
        pid = os.getpid()
        deadline = time.monotonic() + 2
        self._send(handle, dict(version=3, pid=pid, clientNonce=nonce, resumed=self._connected_before))
        reply = self._read_line(handle, deadline)
        if not isinstance(reply, dict) or type(reply.get('version')) is not int or reply['version'] not in (2, 3) or reply.get('clientNonce') != nonce:
            raise ValueError('Invalid authentication reply')
        if reply.get('action') == 'stop':
            if set(reply) != {'version', 'action', 'pid', 'clientNonce'} or type(reply.get('pid')) is not int or reply['pid'] != pid:
                raise ValueError('Invalid stop reply')
            raise ConnectionAbortedError('Host declined this session')
        if reply['version'] != 3 or set(reply) != {'version', 'pid', 'clientNonce', 'token', 'credential', 'hostPort'} or type(reply['hostPort']) is not int or not 1 <= reply['hostPort'] <= 65535 or type(reply.get('pid')) is not int or reply['pid'] != pid or not _capability(reply['token']) or not _capability(reply['credential']):
            raise ValueError('Invalid authentication session')
        self._send(handle, dict(version=3, clientNonce=nonce))
        ready = self._read_line(handle, deadline)
        if not isinstance(ready, dict) or set(ready) != {'version', 'clientNonce'} or type(ready.get('version')) is not int or ready['version'] != 3 or ready['clientNonce'] != nonce:
            raise ValueError('Invalid authentication confirmation')
        self._connected_before = True
        self._set_token(reply['token'], reply['credential'], reply['hostPort'])

    def _run(self):
        """Reconnect after closure, revoking tokens before the next attempt."""
        while True:
            handle = None
            try:
                handle = _kernel.CreateFileW(self._pipe, 0xC0000000, 0, None, 3, 0, None)
                if handle == ctypes.c_void_p(-1).value:
                    handle = None
                    raise ctypes.WinError(ctypes.get_last_error())
                self._handshake(handle)
                while True:
                    if _peek(handle):
                        raise ValueError('Unexpected authenticated pipe data')
                    time.sleep(.05)
            except Exception:
                pass
            finally:
                self._set_token(None)
                if handle is not None:
                    _kernel.CloseHandle(handle)
            time.sleep(1)


auth = OpenServiceAuth()
