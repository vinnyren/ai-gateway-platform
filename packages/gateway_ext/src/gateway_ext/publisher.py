"""把插件事件写入 Valkey Stream。

在 LiteLLM 日志回调中执行（响应已返回给客户端之后），不阻塞请求。连接地址取自
GATEWAY_VALKEY_URL，与 LiteLLM 自身的缓存/限流实例分开（ADR-0012 要求独立监控积压）。
各发布者共用一个连接池。
"""

import logging
import os

import redis.asyncio as redis
from pydantic import BaseModel

from gw_contracts.events import CONTENT_STREAM, USAGE_STREAM

logger = logging.getLogger("gateway_ext.publisher")

# 积压上限：近似裁剪，防止 worker 长时间停摆时打满 Valkey 内存。正常积压远低于此值
STREAM_MAXLEN = 1_000_000
# 内容消息远大于结算事件，上限更低；超出即丢弃最旧的内容，必须对积压告警（ADR-0016）
CONTENT_STREAM_MAXLEN = int(os.environ.get("GATEWAY_CONTENT_STREAM_MAXLEN", "100000"))

_shared: "redis.Redis | None" = None


def _shared_client() -> "redis.Redis":
    global _shared
    if _shared is None:
        _shared = redis.from_url(os.environ.get("GATEWAY_VALKEY_URL", "redis://localhost:6379/0"))
    return _shared


class StreamPublisher:
    def __init__(self, stream: str, maxlen: int, client: "redis.Redis | None" = None) -> None:
        self._client = client
        self._stream = stream
        self._maxlen = maxlen

    async def publish(self, event: BaseModel) -> bool:
        """成功返回 True。失败只记日志不抛出：日志回调不能影响调用本身。"""
        try:
            await (self._client or _shared_client()).xadd(
                self._stream,
                {"event": event.model_dump_json()},
                maxlen=self._maxlen,
                approximate=True,
            )
        except Exception:
            logger.exception(
                "failed to publish to %s call_id=%s", self._stream, getattr(event, "call_id", "?")
            )
            return False
        return True


class UsagePublisher(StreamPublisher):
    def __init__(self, client: "redis.Redis | None" = None, stream: str = USAGE_STREAM) -> None:
        super().__init__(stream, STREAM_MAXLEN, client)


class ContentPublisher(StreamPublisher):
    def __init__(self, client: "redis.Redis | None" = None, stream: str = CONTENT_STREAM) -> None:
        super().__init__(stream, CONTENT_STREAM_MAXLEN, client)
