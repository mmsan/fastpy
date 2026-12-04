"""Run isolated Python admission checks without starting FastPy or its UI."""
import base64
import hashlib
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ['FAST_OPEN_SERVICE_TOKEN'] = 'isolated-python-test-token'
from utils import open_service_auth as module
from utils import message_bus as bus


def handshake_checks():
    """Check nonce binding, final acknowledgement, and revocation notifications."""
    session = module.OpenServiceAuth()
    token = base64.b64encode(b't' * 32).decode('ascii')
    credential = base64.b64encode(b'c' * 32).decode('ascii')
    nonce = 'a' * 64
    reply = dict(version=3, pid=os.getpid(), clientNonce=nonce, token=token, credential=credential, hostPort=49161)
    sent = []
    changes = []
    session.subscribe(lambda: changes.append(session._token))
    def read(handle, deadline):
        """Keep the token unavailable until confirmation has arrived."""
        assert session._token is None
        return reply if len(sent) == 1 else dict(version=3, clientNonce=nonce)
    with patch.object(module.secrets, 'token_hex', return_value=nonce), patch.object(session, '_send', side_effect=lambda handle, value: sent.append(value)), patch.object(session, '_read_line', side_effect=read):
        session._handshake(None)
    assert sent == [dict(version=3, pid=os.getpid(), clientNonce=nonce, resumed=False), dict(version=3, clientNonce=nonce)]
    assert changes == [token]
    with patch.object(session, 'metadata', return_value=(("x-fast-open-token", token),)):
        assert session.connection() == ((("x-fast-open-token", token),), 49161)
    session._set_token(None)
    assert session._host_port == 0
    assert changes == [token, None]
    reply['clientNonce'] = 'b' * 64
    with patch.object(module.secrets, 'token_hex', return_value=nonce), patch.object(session, '_send'), patch.object(session, '_read_line', return_value=reply):
        try:
            session._handshake(None)
        except ValueError:
            pass
        else:
            raise AssertionError('Invalid nonce was accepted')
    assert session._token is None
    reply['clientNonce'] = nonce
    for port in (0, 65536, True, '49161', None):
        reply['hostPort'] = port
        with patch.object(module.secrets, 'token_hex', return_value=nonce), patch.object(session, '_send'), patch.object(session, '_read_line', return_value=reply):
            try:
                session._handshake(None)
            except ValueError:
                pass
            else:
                raise AssertionError('Invalid Host port was accepted')
        assert session._token is None
    assert not module._capability('not-base64')
    assert not module._capability(base64.b64encode(b'short').decode('ascii'))
    with patch.object(module, '_peek', return_value=0), patch.object(module.time, 'monotonic', side_effect=[0, 3]), patch.object(module.time, 'sleep'):
        try:
            session._read_line(None, 2)
        except TimeoutError:
            pass
        else:
            raise AssertionError('Handshake did not time out')


def retry_checks():
    """Verify unavailable pipes retry in one worker and metadata waits are bounded."""
    os.environ['FAST_PYTHON_SERVICE_PIPE'] = r'\\.\pipe\FastPythonAuthMissing.' + str(os.getpid())
    session = module.OpenServiceAuth()
    attempts = []
    original = session._handshake
    def fail(handle):
        """Record and reject each fake connection attempt."""
        attempts.append(time.monotonic())
        raise ValueError('isolated handshake failure')
    with patch.object(module._kernel, 'CreateFileW', return_value=123), patch.object(module._kernel, 'CloseHandle'), patch.object(session, '_handshake', side_effect=fail):
        assert session.metadata(.05) is None
        worker = session._worker
        time.sleep(1.05)
        assert session.metadata(0) is None
        assert session._worker is worker and len(attempts) >= 2
    session._handshake = original


def stream_checks():
    """Verify rotated capabilities cancel and replace existing RPC streams."""
    class Stream:
        """Minimal cancellable RPC response stream."""
        def __init__(self):
            """Start an uncancelled fake stream."""
            self.cancelled = False
        def cancel(self):
            """Record a subscription cancellation."""
            self.cancelled = True
        def __next__(self):
            """Deliver one deterministic message."""
            return type('Message', (), dict(topic='probe', data='ok'))()
    class Failure(bus.grpc.RpcError):
        """Represent an RPC that fails before returning a response stream."""
        def code(self):
            """Return a non-transport failure."""
            return bus.grpc.StatusCode.PERMISSION_DENIED
        def details(self):
            """Return a credential-free test error."""
            return 'isolated subscription failure'
    class Stub:
        """Record metadata used to open each subscription."""
        def __init__(self):
            """Start with no opened streams."""
            self.calls = []
            self.fail_once = True
        def Subscribe(self, request, metadata):
            """Return a new fake response stream."""
            if self.fail_once:
                self.fail_once = False
                raise Failure()
            stream = Stream()
            self.calls.append((metadata, stream))
            return stream
    assert 'FAST_OPEN_SERVICE_TOKEN' not in os.environ
    stub = Stub()
    owner = type('Owner', (), {'_transport': lambda self, connection: (None, stub)})()
    subscription = bus.MessageBusSubscription(owner, ['probe'])
    with patch('builtins.print') as output, patch.object(bus.time, 'sleep'):
        assert subscription.parse_response() == ['message', 'probe', 'ok']
    assert output.call_count == 1
    assert 'isolated subscription failure' in output.call_args.args[0]
    first = stub.calls[0][1]
    module.auth._set_token('rotated-isolated-token')
    assert first.cancelled
    assert subscription.parse_response() == ['message', 'probe', 'ok']
    assert stub.calls[-1][0] == (('x-fast-open-token', 'rotated-isolated-token'),)

    class StaleMessageStream(Stream):
        def __next__(self):
            """Rotate the session as the old stream returns buffered data."""
            module.auth._set_token('rotated-during-read')
            return type('Message', (), dict(topic='stale', data='old'))()

    class StaleMessageStub:
        def __init__(self):
            """Record both the stale and replacement subscriptions."""
            self.calls = []
        def Subscribe(self, request, metadata):
            """Yield stale data once, then a fresh-session response."""
            self.calls.append(metadata)
            return StaleMessageStream() if len(self.calls) == 1 else Stream()

    stale_stub = StaleMessageStub()
    stale_owner = type('Owner', (), {'_transport': lambda self, connection: (None, stale_stub)})()
    stale_subscription = bus.MessageBusSubscription(stale_owner, ['probe'])
    with patch('builtins.print'), patch.object(bus.time, 'sleep'):
        assert stale_subscription.parse_response() == ['message', 'probe', 'ok']
    assert stale_stub.calls == [
        (('x-fast-open-token', 'rotated-isolated-token'),),
        (('x-fast-open-token', 'rotated-during-read'),),
    ]
    stale_subscription._remove_auth_listener()

    class CancelledStream(Stream):
        def __next__(self):
            """Replace this stream locally before it reports cancellation."""
            subscription_to_cancel._cancel_stream()
            raise Failure()

    class ReplacementStub:
        def __init__(self):
            """Count stream replacements."""
            self.calls = 0
        def Subscribe(self, request, metadata):
            """Return a cancelled stream once, followed by a live stream."""
            self.calls += 1
            return CancelledStream() if self.calls == 1 else Stream()

    replacement_stub = ReplacementStub()
    replacement_owner = type('Owner', (), {'_transport': lambda self, connection: (None, replacement_stub)})()
    subscription_to_cancel = bus.MessageBusSubscription(replacement_owner, ['probe'])
    with patch('builtins.print') as output, patch.object(bus.time, 'sleep'):
        assert subscription_to_cancel.parse_response() == ['message', 'probe', 'ok']
    output.assert_not_called()
    subscription_to_cancel._remove_auth_listener()

    class TransportFailure(Failure):
        """Represent a transient subscription transport failure."""
        def __init__(self, code):
            self.status = code
        def code(self):
            """Return the simulated transport status."""
            return self.status

    class TransportStub:
        """Fail repeatedly, recover, then fail again on the next read."""
        def __init__(self):
            self.results = iter([bus.grpc.StatusCode.UNAVAILABLE, bus.grpc.StatusCode.CANCELLED,
                                 bus.grpc.StatusCode.DEADLINE_EXCEEDED, None,
                                 bus.grpc.StatusCode.UNAVAILABLE, None])
        def Subscribe(self, request, metadata):
            """Return a stream or raise the next transport failure."""
            result = next(self.results)
            if result is not None:
                raise TransportFailure(result)
            return Stream()

    transport_stub = TransportStub()
    transport_owner = type('Owner', (), {'_transport': lambda self, connection: (None, transport_stub)})()
    transport_subscription = bus.MessageBusSubscription(transport_owner, ['probe'])
    with patch('builtins.print') as output, patch.object(bus.time, 'sleep'):
        assert transport_subscription.parse_response() == ['message', 'probe', 'ok']
        transport_subscription._cancel_stream()
        assert transport_subscription.parse_response() == ['message', 'probe', 'ok']
    assert [call.args[0] for call in output.call_args_list] == [
        'gRPC 消息订阅中断: UNAVAILABLE', 'gRPC 消息订阅中断: UNAVAILABLE']
    transport_subscription._remove_auth_listener()
    module.auth._set_token(None)
    assert stub.calls[-1][1].cancelled
    subscription._remove_auth_listener()


def publish_error_checks():
    """Suppress only publish failures that complete after the captured session is revoked."""
    class Failure(bus.grpc.RpcError):
        """Represent a deterministic publish transport failure."""
        def details(self):
            """Return a non-sensitive test diagnostic."""
            return 'isolated publish failure'

    current = module.auth
    original_legacy = current._legacy
    current._legacy = True
    calls = []
    class Channel:
        def close(self):
            """Accept client cleanup without external transport effects."""
            pass
    class Stub:
        def Publish(self, request, timeout, metadata):
            """Rotate once, then fail on the current connection as well."""
            calls.append(request.topic)
            if request.topic == 'rotate':
                current._set_token('publish-session-B')
            raise Failure()

    with patch.object(bus.grpc, 'insecure_channel', return_value=Channel()), \
            patch.object(bus.bus_pb2_grpc, 'MessageBusStub', lambda channel: Stub()), \
            patch('builtins.print') as output:
        client = bus.MessageBus(address='127.0.0.1:49163')
        try:
            current._set_token('publish-session-A')
            assert client.publish('rotate') == 0
            output.assert_not_called()
            assert calls == ['rotate']
            assert client.publish('current') == 0
            assert output.call_count == 1
            assert 'isolated publish failure' in output.call_args.args[0]
        finally:
            current._set_token(None)
            client._remove_auth_listener()
    current._legacy = original_legacy


def transport_checks():
    """A surviving client must pair the new capability with the new port, and close stale channels."""
    opened = []
    calls = []
    class Channel:
        def __init__(self, address):
            self.address, self.closed = address, False
        def close(self):
            self.closed = True
        def unary_unary(self, route, request_serializer, response_deserializer):
            assert route == '/fastGrpc.Exe/emit'
            def call(request, timeout, metadata):
                calls.append((self.address, metadata, request.topic))
                return type('Reply', (), {'ok': True, 'data': '{"ok":true}'})()
            return call
    class Stub:
        def __init__(self, channel):
            self.channel = channel
        def Publish(self, request, timeout, metadata):
            calls.append((self.channel.address, metadata))
            return type('Reply', (), {'ok': True})()
    def channel(address, options):
        result = Channel(address)
        opened.append(result)
        return result
    current = module.auth
    current._legacy = False
    with patch.object(current, 'metadata', side_effect=lambda timeout=2: (("x-fast-open-token", current._token),) if current._token else None), patch.object(bus.grpc, 'insecure_channel', side_effect=channel), patch.object(bus.bus_pb2_grpc, 'MessageBusStub', Stub):
        client = bus.MessageBus()
        try:
            assert client.publish('probe') == 0 and not opened
            current._set_token('synthetic-A', host_port=49161)
            first = current.connection()
            assert client.publish('probe') == 1
            assert calls[-1] == ('127.0.0.1:49161', (("x-fast-open-token", 'synthetic-A'),))
            current._set_token(None)
            assert opened[-1].closed and client.publish('probe') == 0
            current._set_token('synthetic-B', host_port=49162)
            assert current.connection(expected_metadata=first[0]) is None
            try:
                client._transport(first)
            except RuntimeError:
                pass
            else:
                raise AssertionError('Stale admission was reused')
            assert client.publish('probe') == 1
            assert calls[-1] == ('127.0.0.1:49162', (("x-fast-open-token", 'synthetic-B'),))
            assert len(opened) == 2
            assert client.request_python_identity({'synthetic': True}, current.connection()[0], 2) == {'ok': True}
            assert calls[-1] == ('127.0.0.1:49162', (("x-fast-open-token", 'synthetic-B'),), 'pythonScriptIdentity')
            current._set_token('synthetic-C', host_port=49162)
            assert opened[-1].closed and client.publish('probe') == 1
            assert calls[-1][1] == (("x-fast-open-token", 'synthetic-C'),)
        finally:
            current._set_token(None)
            client._remove_auth_listener()


if __name__ == '__main__':
    expected = os.path.realpath(os.path.abspath(sys.argv[0])).lower() + '\n' + module._username().lower()
    assert module._pipe_name().endswith(hashlib.sha256(expected.encode('utf-8')).hexdigest())
    handshake_checks()
    retry_checks()
    stream_checks()
    publish_error_checks()
    transport_checks()
    print('Python path admission checks passed')
