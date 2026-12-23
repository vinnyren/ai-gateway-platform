"""从随包发布的协议描述符读取消息类型，不依赖 protoc 运行时或网络反射。"""

from importlib.resources import files
from typing import Any

from google.protobuf.descriptor_pb2 import FileDescriptorSet
from google.protobuf.descriptor_pool import DescriptorPool
from google.protobuf.message_factory import GetMessageClass

_schema = FileDescriptorSet.FromString(files("portal_api").joinpath("management.pb").read_bytes())
DESCRIPTOR = DescriptorPool().Add(_schema.file[0])
SERVICE = DESCRIPTOR.services_by_name["Management"]


def __getattr__(name: str) -> Any:
    descriptor = DESCRIPTOR.message_types_by_name.get(name)
    if not descriptor:
        raise AttributeError(name)
    return GetMessageClass(descriptor)
