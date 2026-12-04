"""Execution attribution, separate from Host authorization and global transport.

Functional entry points switch this context; ordinary helpers inherit it. Missing
IDs never fall back to the project namespace and are never written by this module.
"""
import contextvars
import inspect
import re
from dataclasses import dataclass
from functools import wraps
from types import MappingProxyType


_BASE62 = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
_current = contextvars.ContextVar('fast_script_identity', default=None)
_resolver = None


class ScriptIdentityError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(f'{code} {message}')


def canonical_script_id(value):
    """Decode source Base62 or UUID spelling, preserving the same RFC byte order."""
    if not isinstance(value, str):
        return None
    if re.fullmatch(r'[0-9A-Za-z]{22}', value):
        number = 0
        for character in value:
            number = number * 62 + _BASE62.index(character)
        if not 0 < number < 1 << 128:
            return None
        hexadecimal = f'{number:032x}'
    elif re.fullmatch(r'[0-9a-fA-F]{32}', value):
        hexadecimal = value.lower()
    elif re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', value):
        hexadecimal = value.replace('-', '').lower()
    else:
        return None
    if hexadecimal == '0' * 32:
        return None
    return '-'.join((hexadecimal[:8], hexadecimal[8:12], hexadecimal[12:16],
                     hexadecimal[16:20], hexadecimal[20:]))


def base62_script_id(value):
    canonical = canonical_script_id(value)
    if canonical is None:
        raise ValueError('Invalid script UUID')
    number = int(canonical.replace('-', ''), 16)
    result = ''
    while number:
        number, remainder = divmod(number, 62)
        result = _BASE62[remainder] + result
    return result.rjust(22, '0')


def _normalize(identity):
    if not isinstance(identity, (dict, MappingProxyType)):
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_UNKNOWN', 'The executing script identity is unknown.')
    identity = dict(identity)
    entry = identity.get('entryFile')
    if (identity.get('kind') not in ('script', 'project') or
            not isinstance(entry, str) or not entry or len(entry) > 4096 or '\0' in entry or
            identity.get('language') not in ('javascript', 'python', 'csharp')):
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_UNKNOWN', 'The executing script identity is unknown.')
    raw = identity.get('scriptId')
    canonical = canonical_script_id(raw) if raw is not None else None
    source = identity.get('sourceId', raw if isinstance(raw, str) and len(raw) == 22 else None)
    if raw is not None and canonical is None or identity['kind'] == 'project' and canonical is not None:
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_INVALID', 'The executing script ID is invalid.')
    if source is not None and canonical_script_id(source) != canonical:
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_INVALID', 'The source and persistent script IDs differ.')
    identity['scriptId'] = canonical
    if source is not None:
        identity['sourceId'] = source
    return MappingProxyType(identity)


@dataclass
class ScriptContext:
    identity: object


def current_script_identity():
    context = _current.get()
    return context.identity if context is not None else None


def capture_script_context():
    return _current.get()


def script_identity_for_context(context=None):
    context = capture_script_context() if context is None else context
    return context.identity if context is not None else None


def script_identity_display_id(identity=None):
    identity = current_script_identity() if identity is None else identity
    if identity is None or not identity.get('scriptId'):
        return None
    return identity.get('sourceId') or base62_script_id(identity['scriptId'])


def _run(context, callback, args, kwargs):
    if not callable(callback):
        raise TypeError('An entry callback is required')
    token = _current.set(context)
    try:
        result = callback(*args, **kwargs)
    finally:
        _current.reset(token)
    if inspect.isawaitable(result):
        async def await_in_context():
            token = _current.set(context)
            try:
                return await result
            finally:
                _current.reset(token)
        return await_in_context()
    return result


def run_with_script_identity(identity, callback, *args, **kwargs):
    return _run(ScriptContext(_normalize(identity)), callback, args, kwargs)


def run_with_project_identity(identity, callback, *args, **kwargs):
    return run_with_script_identity({**dict(identity), 'kind': 'project', 'scriptId': None}, callback, *args, **kwargs)


def run_with_script_context(context, callback, *args, **kwargs):
    if context is not None and not isinstance(context, ScriptContext):
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_UNKNOWN', 'The executing script identity is unknown.')
    return _run(context, callback, args, kwargs)


def bind_script_callback(callback):
    if not callable(callback):
        raise TypeError('A callback is required')
    captured = capture_script_context()
    @wraps(callback)
    def bound(*args, **kwargs):
        # Unknown registrations stay unknown even during an identified dispatch.
        return _run(captured, callback, args, kwargs)
    return bound


def set_script_identity_resolver(resolver):
    """Install a protected persistent writer adapter, never a local source writer.

    Its receipt must include committed=True and scriptId (or id), and must be
    verified by the adapter against its protected source object before returning.
    """
    global _resolver
    if resolver is not None and not callable(resolver):
        raise TypeError('A protected source identity resolver is required')
    _resolver = resolver


def resolve_script_identity(context=None):
    context = capture_script_context() if context is None else context
    if not isinstance(context, ScriptContext):
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_UNKNOWN', 'The executing script identity is unknown.')
    identity = context.identity
    if identity['kind'] == 'project' or identity['scriptId']:
        return identity
    if _resolver is None:
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_WRITE_UNAVAILABLE',
                                  'A protected persistent script ID writer is required before using script storage.')
    receipt = _resolver(identity)
    if inspect.isawaitable(receipt):
        if inspect.iscoroutine(receipt):
            receipt.close()
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED', 'A synchronous verified write receipt is required.')
    if not isinstance(receipt, dict) or receipt.get('committed') is not True:
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED', 'The protected identity write was not confirmed.')
    raw = receipt.get('scriptId', receipt.get('id'))
    canonical = canonical_script_id(raw)
    source = receipt.get('sourceId', raw if isinstance(raw, str) and len(raw) == 22 else None)
    if canonical is None or source is not None and canonical_script_id(source) != canonical:
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_WRITE_UNCONFIRMED', 'The written persistent script identity is invalid.')
    context.identity = _normalize({**dict(identity), 'scriptId': canonical,
                                   **({'sourceId': source} if source is not None else {})})
    return context.identity


def script_storage_scope(identity=None):
    identity = current_script_identity() if identity is None else identity
    if identity is None:
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_UNKNOWN', 'The executing script identity is unknown.')
    if identity.get('kind') == 'project' and identity.get('scriptId') is None:
        return ''
    canonical = canonical_script_id(identity.get('scriptId'))
    if identity.get('kind') != 'script' or canonical is None:
        raise ScriptIdentityError('FAST_SCRIPT_IDENTITY_MISSING', 'A persistent script ID is required for script storage.')
    return canonical
