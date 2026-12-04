"""Fixed-bucket, script-owned automatic JSON data with observable save state.

The public contract matches FastGoTo JS: local calendar days, Monday weeks,
__dataToday:YYYY-MM-DD and __dataWeek:Monday-YYYY-MM-DD scoped keys, with 3/21
 day TTLs. Objects retain the owner and bucket captured when they were obtained.
"""
import datetime
import inspect
import json
import threading
from collections.abc import MutableMapping, MutableSequence

from utils.script_identity import capture_script_context, resolve_script_identity, run_with_script_context, script_storage_scope
from utils.script_db_store import ScriptStorageError


def local_period_bucket(period, now=None):
    """Calendar arithmetic preserves local-date boundaries over DST changes."""
    value = datetime.datetime.now().astimezone() if now is None else now
    day = value.date() if isinstance(value, datetime.datetime) else value
    if not isinstance(day, datetime.date):
        raise TypeError('A local date or datetime is required')
    if period == 'week':
        day -= datetime.timedelta(days=day.weekday())
    elif period != 'today':
        raise TypeError('Use today or week')
    return day.isoformat()


def _json_clone(value):
    def materialize(item, seen):
        if isinstance(item, (_TrackedDict, _TrackedList)):
            item = item._target
        if item is None or isinstance(item, (str, bool, int, float)):
            return item
        if isinstance(item, (dict, list, tuple)):
            marker = id(item)
            if marker in seen:
                raise ValueError('Circular JSON value')
            seen.add(marker)
            try:
                if isinstance(item, dict):
                    if any(not isinstance(key, str) for key in item):
                        raise TypeError('JSON object keys must be strings')
                    return {key: materialize(child, seen) for key, child in item.items()}
                return [materialize(child, seen) for child in item]
            finally:
                seen.remove(marker)
        raise TypeError('The value is not persistable JSON')
    try:
        return json.loads(json.dumps(materialize(value, set()), ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, OverflowError) as error:
        raise ScriptStorageError('FAST_STORAGE_OBJECT_VALUE', 'The value is not persistable JSON') from error


def _document(record):
    if record is None:
        return {}
    if record['type'] != 'string':
        raise ScriptStorageError('FAST_STORAGE_OBJECT_TYPE', 'The automatic data key has a different storage type')
    try:
        value = json.loads(record['value'])
    except (TypeError, ValueError) as error:
        raise ScriptStorageError('FAST_STORAGE_OBJECT_INVALID', 'The stored automatic data is invalid JSON') from error
    if not isinstance(value, dict):
        raise ScriptStorageError('FAST_STORAGE_OBJECT_INVALID', 'The stored automatic data must be an object')
    return _json_clone(value)


class _TrackedDict(MutableMapping):
    def __init__(self, state, target):
        object.__setattr__(self, '_state', state)
        object.__setattr__(self, '_target', target)

    def __getitem__(self, key):
        with self._state.lock:
            return self._state.wrap(self._target[key])

    def __setitem__(self, key, value):
        # Python augmented assignment writes its result back to the parent.
        # Retain that exact owned proxy after +=/|= rather than detaching it.
        if isinstance(value, (_TrackedDict, _TrackedList)) and value._state is self._state:
            with self._state.lock:
                if self._target.get(key) is value._target:
                    return
        if not isinstance(key, str):
            raise ScriptStorageError('FAST_STORAGE_OBJECT_VALUE', 'JSON object keys must be strings')
        value = _json_clone(value)
        with self._state.lock:
            self._target[key] = value
            self._state.mark()

    def __delitem__(self, key):
        with self._state.lock:
            del self._target[key]
            self._state.mark()

    def __iter__(self):
        with self._state.lock:
            return iter(tuple(self._target))

    def __len__(self):
        with self._state.lock:
            return len(self._target)

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as error:
            raise AttributeError(name) from error

    def __setattr__(self, name, value):
        if name.startswith('_'):
            raise AttributeError('Automatic data internals cannot be changed')
        self[name] = value

    def __delattr__(self, name):
        try:
            del self[name]
        except KeyError as error:
            raise AttributeError(name) from error

    def __repr__(self):
        return repr(self.copy())

    def copy(self):
        with self._state.lock:
            return _json_clone(self._target)

    def clear(self):
        with self._state.lock:
            if self._target:
                self._target.clear()
                self._state.mark()

    def update(self, *args, **kwargs):
        values = _json_clone(dict(*args, **kwargs))
        with self._state.lock:
            if values:
                self._target.update(values)
                self._state.mark()

    def __ior__(self, other):
        self.update(other)
        return self


class _TrackedList(MutableSequence):
    def __init__(self, state, target):
        self._state, self._target = state, target

    def __getitem__(self, index):
        with self._state.lock:
            value = self._target[index]
            if isinstance(index, slice):
                return [self._state.wrap(item) for item in value]
            return self._state.wrap(value)

    def __setitem__(self, index, value):
        if not isinstance(index, slice) and isinstance(value, (_TrackedDict, _TrackedList)) and value._state is self._state:
            with self._state.lock:
                if self._target[index] is value._target:
                    return
        if isinstance(index, slice):
            value = _json_clone(list(value))
        else:
            value = _json_clone(value)
        with self._state.lock:
            self._target[index] = value
            self._state.mark()

    def __delitem__(self, index):
        with self._state.lock:
            del self._target[index]
            self._state.mark()

    def __len__(self):
        with self._state.lock:
            return len(self._target)

    def insert(self, index, value):
        value = _json_clone(value)
        with self._state.lock:
            self._target.insert(index, value)
            self._state.mark()

    def extend(self, values):
        values = _json_clone(list(values))
        with self._state.lock:
            if values:
                self._target.extend(values)
                self._state.mark()

    def reverse(self):
        with self._state.lock:
            self._target.reverse()
            self._state.mark()

    def sort(self, *, key=None, reverse=False):
        with self._state.lock:
            # Sort a copy so a failing key/comparison cannot silently modify data.
            values = sorted(self._target, key=(lambda value: key(self._state.wrap(value))) if key else None, reverse=reverse)
            self._target[:] = values
            self._state.mark()

    def clear(self):
        with self._state.lock:
            if self._target:
                self._target.clear()
                self._state.mark()

    def copy(self):
        with self._state.lock:
            return _json_clone(self._target)

    def __repr__(self):
        return repr(self.copy())

    def __eq__(self, other):
        if isinstance(other, _TrackedList):
            other = other.copy()
        return self.copy() == other

    def __iadd__(self, other):
        self.extend(other)
        return self

    def __imul__(self, count):
        with self._state.lock:
            # Clone each repeated item so separate nested entries do not alias.
            self._target[:] = _json_clone(self._target * count)
            self._state.mark()
        return self


class _PeriodState:
    def __init__(self, owner, context, identity, period, bucket, store, record):
        self.owner, self.context, self.identity = owner, context, identity
        self.period, self.bucket, self.store = period, bucket, store
        self.name = '__data' + ('Today' if period == 'today' else 'Week') + ':' + bucket
        self.ttl = (3 if period == 'today' else 21) * 86400
        self.target = _document(record)
        self.revision = record['revision'] if record else None
        self.generation, self.dirty, self.saving, self.error, self.timer = 0, False, False, None, None
        self.saving_thread = None
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.proxies = {}
        self.proxy = self.wrap(self.target)

    def wrap(self, value):
        if not isinstance(value, (dict, list)):
            return value
        existing = self.proxies.get(id(value))
        if existing is not None and existing._target is value:
            return existing
        proxy = _TrackedDict(self, value) if isinstance(value, dict) else _TrackedList(self, value)
        self.proxies[id(value)] = proxy
        return proxy

    def mark(self):
        self.generation += 1
        self.dirty = True
        self.owner._schedule(self)


class ScriptPeriodDataStore:
    def __init__(self, *, store_for_identity, bucket_for_period=local_period_bucket,
                 on_error=None, delay=1.0, schedule=None, cancel=None):
        if not callable(store_for_identity) or not callable(bucket_for_period):
            raise TypeError('Storage and period providers are required')
        self._store_for_identity, self._bucket_for_period = store_for_identity, bucket_for_period
        self._on_error = on_error or (lambda error, state: None)
        self._delay = delay
        self._schedule_callback = schedule or self._timer
        self._cancel = cancel or (lambda timer: timer.cancel())
        self._entries, self._lock, self._disposed = {}, threading.RLock(), False

    @staticmethod
    def _timer(callback, delay):
        timer = threading.Timer(delay, callback)
        timer.daemon = True
        timer.start()
        return timer

    def _schedule(self, state):
        if state.timer is None and not self._disposed:
            def save():
                with state.lock:
                    state.timer = None
                try:
                    run_with_script_context(state.context, self.flush, state.proxy)
                except BaseException:
                    # flush retains edits and reports the captured owner's error.
                    pass
            state.timer = self._schedule_callback(save, self._delay)

    def _state(self, value):
        if not isinstance(value, (_TrackedDict, _TrackedList)) or value._state.owner is not self:
            raise TypeError('An automatic period data object is required')
        return value._state

    def get(self, period):
        if period not in ('today', 'week'):
            raise TypeError('Use today or week')
        if self._disposed:
            raise ScriptStorageError('FAST_STORAGE_CLOSED', 'Automatic data storage is closed')
        context = capture_script_context()
        identity = resolve_script_identity(context)
        scope = script_storage_scope(identity)
        bucket = self._bucket_for_period(period)
        if not isinstance(bucket, str) or not bucket or len(bucket) > 128:
            raise TypeError('A fixed date bucket is required')
        key = (scope, period, bucket)
        with self._lock:
            if key not in self._entries:
                store = self._store_for_identity(identity)
                name = '__data' + ('Today' if period == 'today' else 'Week') + ':' + bucket
                self._entries[key] = _PeriodState(self, context, identity, period, bucket, store, store.read_record(name))
            return self._entries[key].proxy

    def state(self, value):
        state = self._state(value)
        with state.lock:
            error = state.error
            return {'scriptId': state.identity.get('scriptId'), 'period': state.period, 'bucket': state.bucket,
                    'pending': state.dirty, 'saving': state.saving, 'ready': True, 'revision': state.revision,
                    'error': {'code': getattr(error, 'code', 'FAST_STORAGE_WRITE_FAILED'), 'message': str(error)} if error else None}

    def _report(self, state, error):
        with state.lock:
            state.error = error
        try:
            run_with_script_context(state.context, self._on_error, error, self.state(state.proxy))
        except BaseException:
            pass

    def flush(self, value):
        state = self._state(value)
        with state.condition:
            while state.saving:
                if state.saving_thread == threading.get_ident():
                    raise ScriptStorageError('FAST_STORAGE_TRANSACTION', 'An automatic data save cannot reenter its own updater')
                state.condition.wait()
            if state.timer is not None:
                self._cancel(state.timer)
                state.timer = None
            if not state.dirty:
                return self.state(value)
            snapshot = json.dumps(_json_clone(state.target), ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            generation, revision = state.generation, state.revision
            state.saving = True
            state.saving_thread = threading.get_ident()
        try:
            committed = state.store.compare_and_set(state.name, revision, snapshot, state.ttl)
            with state.lock:
                state.revision, state.error = committed['revision'], None
                if state.generation == generation:
                    state.dirty = False
                elif state.timer is None:
                    self._schedule(state)
        except BaseException as error:
            self._report(state, error)
            raise
        finally:
            with state.condition:
                state.saving = False
                state.saving_thread = None
                state.condition.notify_all()
        return self.state(value)

    def retry(self, value):
        # Never silently merge a stale full-document snapshot over another writer.
        return self.flush(value)

    def update(self, value, updater):
        state = self._state(value)
        if not callable(updater):
            raise TypeError('A synchronous updater is required')
        if inspect.iscoroutinefunction(updater):
            raise ScriptStorageError('FAST_STORAGE_ASYNC_UPDATE', 'An atomic updater must be synchronous')
        with state.condition:
            while state.saving:
                if state.saving_thread == threading.get_ident():
                    raise ScriptStorageError('FAST_STORAGE_TRANSACTION', 'An automatic data save cannot reenter its own updater')
                state.condition.wait()
            if state.dirty:
                raise ScriptStorageError('FAST_STORAGE_PENDING_CHANGES', 'Save or resolve pending edits before an atomic data update')
            state.saving = True
            state.saving_thread = threading.get_ident()
            # All automatic-data edits use this lock. Other threads resume only
            # after the exact committed root and revision have been installed.
            try:
                generation = state.generation
                committed = None
                def update_document(text):
                    nonlocal committed
                    document = _document(None if text is None else {'type': 'string', 'value': text})
                    result = updater(document)
                    if inspect.isawaitable(result):
                        if inspect.iscoroutine(result):
                            result.close()
                        raise ScriptStorageError('FAST_STORAGE_ASYNC_UPDATE', 'An atomic updater must be synchronous')
                    if state.generation != generation:
                        raise ScriptStorageError('FAST_STORAGE_PENDING_CHANGES', 'The updater changed the live automatic data object')
                    committed = _json_clone(document if result is None else result)
                    if not isinstance(committed, dict):
                        raise ScriptStorageError('FAST_STORAGE_OBJECT_VALUE', 'Automatic data must remain an object')
                    return json.dumps(committed, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
                record = state.store.atomic_update_record(state.name, update_document, state.ttl)
                # The revision is returned from the same transaction. Reading
                # again could adopt another writer's newer revision incorrectly.
                state.target.clear()
                state.target.update(committed)
                state.revision, state.error = record['revision'], None
            except BaseException as error:
                self._report(state, error)
                raise
            finally:
                state.saving = False
                state.saving_thread = None
                state.condition.notify_all()
        return state.proxy

    def flush_all(self):
        with self._lock:
            states = tuple(self._entries.values())
        return [self.flush(state.proxy) for state in states if state.dirty]

    def dispose(self):
        with self._lock:
            self._disposed = True
            for state in self._entries.values():
                with state.lock:
                    if state.timer is not None:
                        self._cancel(state.timer)
                        state.timer = None
