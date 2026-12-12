"""把结算事件写入 Valkey Stream。

在 LiteLLM 日志回调中执行（响应已返回给客户端之后），不阻塞请求。连接地址取自
GATEWAY_VALKEY_URL，与 LiteLLM 自身的缓存/限流实例分开（ADR-0012 要求独立监控积压）。
"""

import logging
import os

import redis.asyncio as redis

from gw_contracts.events import USAGE_STREAM, UsageEvent

logger = logging.getLogger("gateway_ext.publisher")

# 积压上限：近似裁剪，防止 worker 长时间停摆时打满 Valkey 内存。正常积压远低于此值
STREAM_MAXLEN = 1_000_000


class UsagePublisher:
    def __init__(self, client: "redis.Redis | None" = None, stream: str = USAGE_STREAM) -> None:
        self._client = client
        self._stream = stream

    def _get_client(self) -> "redis.Redis":
        if self._client is None:
            url = os.environ.get("GATEWAY_VALKEY_URL", "redis://localhost:6379/0")
            self._client = redis.from_url(url)
        return self._client

    async def publish(self, event: UsageEvent) -> bool:
        """成功返回 True。失败只记日志不抛出：日志回调不能影响调用本身。"""
        try:
            await self._get_client().xadd(
                self._stream,
                {"event": event.model_dump_json()},
                maxlen=STREAM_MAXLEN,
                approximate=True,
            )
        except Exception:
            logger.exception("failed to publish usage event call_id=%s", event.call_id)
            return False
        return True
