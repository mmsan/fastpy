"""Read-only Windows original-object snapshots. This module never writes source."""
import contextlib
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path

from utils.script_identity import ScriptIdentityError

MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_INVENTORY_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class SourceSnapshot:
    path: str
    source: bytes
    file_id: str
    object_id: tuple

    @property
    def sha256(self):
        return hashlib.sha256(self.source).hexdigest()


def _fail():
    raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_SOURCE_CHANGED', 'A protected physical source snapshot is unavailable.')


def _physical(path):
    path = os.path.abspath(os.fspath(path))
    if os.path.normcase(os.path.realpath(path)) != os.path.normcase(path):
        _fail()
    return path


def functional_files(project_root):
    project = _physical(project_root)
    if project == os.path.abspath(os.path.join(project, os.pardir)):
        _fail()
    result, visited = [], 0
    for category in ('cmd', 'api', 'clipboard_cmd'):
        top = os.path.join(project, category)
        if not os.path.isdir(top):
            continue
        pending = [top]
        while pending:
            directory = pending.pop()
            visited += 1
            if visited > 50000:
                _fail()
            _physical(directory)
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name.startswith('.') or entry.name == '__pycache__':
                        continue
                    if entry.is_symlink() or getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400:
                        _fail()
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif entry.name.lower().endswith('.py') and entry.name != '__init__.py':
                        if len(result) >= 20000:
                            _fail()
                        result.append(_physical(entry.path))
    if len({os.path.normcase(path) for path in result}) != len(result):
        _fail()
    return sorted(result, key=os.path.normcase)


@contextlib.contextmanager
def protected_source(path, project_root):
    """Deny write/delete on the file and delete on every physical ancestor."""
    if os.name != 'nt':
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_WRITE_UNAVAILABLE', 'Windows original-object verification is required.')
    path, project = _physical(path), _physical(project_root)
    if os.path.normcase(os.path.commonpath((path, project))) != os.path.normcase(project) or path == project:
        _fail()
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    kernel.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    kernel.ReadFile.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
    kernel.ReadFile.restype = wintypes.BOOL

    class Information(ctypes.Structure):
        _fields_ = [('attributes', wintypes.DWORD), ('creation', wintypes.FILETIME), ('access', wintypes.FILETIME),
                   ('write', wintypes.FILETIME), ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD), ('size_low', wintypes.DWORD),
                   ('links', wintypes.DWORD), ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]
    kernel.GetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.POINTER(Information))
    kernel.GetFileInformationByHandle.restype = wintypes.BOOL
    handles = []

    def open_verified(value, directory):
        handle = kernel.CreateFileW(value, 0 if directory else 0x80000000, 3 if directory else 1, None, 3,
                                    0x02200000 if directory else 0x80200000, None)
        if handle == ctypes.c_void_p(-1).value:
            _fail()
        handles.append(handle)
        info, buffer = Information(), ctypes.create_unicode_buffer(32768)
        length = kernel.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        final = buffer.value
        if final.startswith('\\\\?\\UNC\\'):
            final = '\\\\' + final[8:]
        elif final.startswith('\\\\?\\'):
            final = final[4:]
        if not kernel.GetFileInformationByHandle(handle, ctypes.byref(info)) or not 0 < length < len(buffer):
            _fail()
        if info.attributes & 0x400 or bool(info.attributes & 0x10) != directory or os.path.normcase(final.rstrip('\\')) != os.path.normcase(value.rstrip('\\')):
            _fail()
        if not directory and (info.links != 1 or (info.size_high << 32 | info.size_low) > MAX_SOURCE_BYTES):
            _fail()
        return handle, info

    try:
        parent = Path(path).parent
        for ancestor in (parent, *parent.parents):
            open_verified(str(ancestor), True)
        handle, info = open_verified(path, False)
        data = bytearray()
        while True:
            buffer, read = ctypes.create_string_buffer(65536), wintypes.DWORD()
            if not kernel.ReadFile(handle, buffer, len(buffer), ctypes.byref(read), None):
                _fail()
            if not read.value:
                break
            data.extend(buffer.raw[:read.value])
            if len(data) > MAX_SOURCE_BYTES:
                _fail()
        if len(data) != info.size_high << 32 | info.size_low:
            _fail()
        index = info.index_high << 32 | info.index_low
        yield SourceSnapshot(path, bytes(data), str(index), (info.volume, index))
    finally:
        for handle in reversed(handles):
            kernel.CloseHandle(handle)
