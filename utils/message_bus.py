import threading
import time
import uuid
import os

import grpc

from proto import bus_pb2, bus_pb2_grpc

from utils.open_service_auth import auth


def _default_address():
    """Use only the complete broker-provided endpoint set in an isolated test run."""
    names = ('CSHARP', 'NODE', 'EDITOR', 'HTTP')
    variables = ('FAST_TEST_RUN_ID', 'FAST_TEST_ROOT', 'FAST_DB_PATH') + tuple('FAST_PORT_' + name for name in names)
    if not any(name in os.environ for name in variables):
        return '127.0.0.1:9070'
    if not all(os.environ.get(name) for name in variables):
        raise RuntimeError('Incomplete Fast test endpoint configuration')
    run_id = os.environ['FAST_TEST_RUN_ID']
    if len(run_id) != 32 or any(char not in '0123456789abcdefABCDEF' for char in run_id):
        raise RuntimeError('Invalid Fast test instance identity')
    root = os.environ['FAST_TEST_ROOT']
    database = os.environ['FAST_DB_PATH']
    if not os.path.isabs(root) or not os.path.isabs(database) or os.path.normcase(os.path.commonpath((root, database))) != os.path.normcase(os.path.abspath(root)) or os.path.normcase(os.path.abspath(root)) == os.path.normcase(os.path.abspath(database)):
        raise RuntimeError('Invalid Fast test database path')
    ports = []
    for name in names:
        raw = os.environ['FAST_PORT_' + name]
        if not raw.isascii() or not raw.isdecimal():
            raise RuntimeError('Invalid Fast test endpoint')
        port = int(raw)
        if port < 1024 or port > 65535 or 9070 <= port <= 9073:
            raise RuntimeError('Invalid Fast test endpoint')
        ports.append(port)
    if len(set(ports)) != len(ports):
        raise RuntimeError('Duplicate Fast test endpoints')
    return f'127.0.0.1:{ports[0]}'


class MessageBus:
    def __init__(self, address=None):
        """Connect to an explicit probe address or the validated broker endpoint."""
        explicit = address is not None
        address = address if explicit else _default_address()
        self._address = address
        self._explicit = explicit
        self._lock = threading.RLock()
        self._channel = self._stub = self._session = None
        self._remove_auth_listener = auth.subscribe(self._discard_transport)

    def _discard_transport(self):
        """Close the obsolete channel before later requests can reuse its endpoint."""
        with self._lock:
            channel = self._channel
            self._channel = self._stub = self._session = None
        if channel is not None:
            channel.close()

    def _transport(self, connection):
        """Bind a channel and capability to one current admission; never substitute a new token."""
        metadata, port = connection
        with self._lock:
            if auth.connection(timeout=0, expected_metadata=metadata) != connection:
                raise RuntimeError('Python Host session changed')
            if self._session != connection:
                self._discard_transport()
                address = self._address if self._explicit or port is None else f'127.0.0.1:{port}'
                channel = grpc.insecure_channel(address, options=(
                    ('grpc.max_receive_message_length', 32 * 1024 * 1024),
                    ('grpc.max_send_message_length', 32 * 1024 * 1024),
                ))
                if auth.connection(timeout=0, expected_metadata=metadata) != connection:
                    channel.close()
                    raise RuntimeError('Python Host session changed')
                self._channel = channel
                self._stub = bus_pb2_grpc.MessageBusStub(channel)
                self._session = connection
            return self._channel, self._stub

    def publish(self, topic, data=''):
        """Publish using the current admitted host session, if available."""
        if data is None:
            data = ''
        elif not isinstance(data, str):
            data = str(data)
        connection = auth.connection()
        if connection is None:
            return 0
        metadata, _ = connection
        try:
            _, stub = self._transport(connection)
            reply = stub.Publish(bus_pb2.BusMessage(
                topic=topic, data=data, source='python', message_id=uuid.uuid4().hex,
            ), timeout=2, metadata=metadata)
            return 1 if reply.ok else 0
        except RuntimeError:
            return 0
        except grpc.RpcError as error:
            if auth.connection(timeout=0, expected_metadata=metadata) == connection:
                print(f'gRPC 消息发布失败: {error.details()}')
            return 0

    def request_python_identity(self, body, metadata, timeout):
        """Use the fixed authenticated Exe RPC, never Publish or a caller-selected topic."""
        import json
        from proto import base_pb2
        connection = auth.connection(timeout=0, expected_metadata=metadata)
        if connection is None:
            raise RuntimeError('Python Host session changed')
        channel, _ = self._transport(connection)
        call = channel.unary_unary('/fastGrpc.Exe/emit',
            request_serializer=base_pb2.RequestCommon.SerializeToString,
            response_deserializer=base_pb2.Response.FromString)
        reply = call(base_pb2.RequestCommon(topic='pythonScriptIdentity',
            data=json.dumps(body, ensure_ascii=True, separators=(',', ':'))), timeout=timeout, metadata=metadata)
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Ambiguous identity reply')
                result[key] = value
            return result
        result = json.loads(reply.data, object_pairs_hook=unique)
        if not isinstance(result, dict) or bool(result.get('ok')) != reply.ok:
            raise ValueError('Unconfirmed identity reply')
        return result

    def subscription(self, topics):
        return MessageBusSubscription(self, topics)


class MessageBusSubscription:
    def __init__(self, owner, topics):
        self._owner = owner
        self._topics = list(topics)
        self._responses = None
        self._lock = threading.Lock()
        self._remove_auth_listener = None
        self._transport_failure_reported = False

    def listen(self):
        return self

    def _cancel_stream(self):
        """Cancel the current stream when its admission session changes."""
        with self._lock:
            responses = self._responses
            self._responses = None
        if responses is not None:
            responses.cancel()

    def parse_response(self):
        """Wait for admission and resume subscriptions after session rotation."""
        if self._remove_auth_listener is None:
            self._remove_auth_listener = auth.subscribe(self._cancel_stream)
        while True:
            connection = auth.connection()
            if connection is None:
                continue
            metadata, _ = connection
            responses = None
            try:
                _, stub = self._owner._transport(connection)
                with self._lock:
                    if self._responses is None:
                        request = bus_pb2.SubscribeRequest(
                            client_id='python-' + uuid.uuid4().hex, topics=self._topics,
                        )
                        self._responses = stub.Subscribe(request, metadata=metadata)
                        if auth.connection(timeout=0, expected_metadata=metadata) != connection:
                            self._responses.cancel()
                            self._responses = None
                            continue
                    responses = self._responses
                message = next(responses)
                with self._lock:
                    if self._responses is not responses:
                        continue
                    if auth.connection(timeout=0, expected_metadata=metadata) != connection:
                        responses.cancel()
                        self._responses = None
                        continue
                    self._transport_failure_reported = False
                    return ['message', message.topic, message.data]
            except (grpc.RpcError, StopIteration, RuntimeError) as error:
                with self._lock:
                    replaced = responses is not None and self._responses is not responses
                    if self._responses is responses:
                        self._responses = None
                current = auth.connection(timeout=0, expected_metadata=metadata) == connection
                if isinstance(error, grpc.RpcError) and current and not replaced:
                    code = error.code()
                    if code in (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED, grpc.StatusCode.CANCELLED):
                        if not self._transport_failure_reported:
                            print(f'gRPC 消息订阅中断: {code.name}')
                            self._transport_failure_reported = True
                    else:
                        print(f'gRPC 消息订阅中断: {error.details()}')
                time.sleep(.5)


message_bus = MessageBus()
