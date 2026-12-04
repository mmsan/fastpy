"""Bindings for the existing fastGrpc base.proto wire fields; no new RPC schema."""
from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

_file = descriptor_pb2.FileDescriptorProto(name='base.proto', package='fastGrpc', syntax='proto3')
for _name, _fields in (
        ('Request', (('data', 1, descriptor_pb2.FieldDescriptorProto.TYPE_STRING),)),
        ('RequestCommon', (('topic', 1, descriptor_pb2.FieldDescriptorProto.TYPE_STRING),
                           ('data', 2, descriptor_pb2.FieldDescriptorProto.TYPE_STRING))),
        ('Response', (('ok', 1, descriptor_pb2.FieldDescriptorProto.TYPE_BOOL),
                      ('data', 2, descriptor_pb2.FieldDescriptorProto.TYPE_STRING)))):
    _message = _file.message_type.add(name=_name)
    for _field, _number, _type in _fields:
        _message.field.add(name=_field, number=_number, type=_type, label=descriptor_pb2.FieldDescriptorProto.LABEL_OPTIONAL)
DESCRIPTOR = descriptor_pool.Default().AddSerializedFile(_file.SerializeToString())
Request = message_factory.GetMessageClass(DESCRIPTOR.message_types_by_name['Request'])
RequestCommon = message_factory.GetMessageClass(DESCRIPTOR.message_types_by_name['RequestCommon'])
Response = message_factory.GetMessageClass(DESCRIPTOR.message_types_by_name['Response'])
