"""把插件事件写入 Valkey Stream。

在 LiteLLM 日志回调中执行（响应已返回给客户端之后），不阻塞请求。连接地址取自
GATEWAY_VALKEY_URL，与 LiteLLM 自身的缓存/限流实例分开（ADR-0012 要求独立监控积压）。
各发布者共用一个连接池。

地址可以是单实例或 Sentinel（``redis+sentinel://...``，见 gw_contracts.valkey）。主从部署时
设 GATEWAY_VALKEY_MIN_REPLICAS=1：每次 XADD 后用 WAIT 确认至少一个从库已收到，未确认则退避
重发（下游按 call_id 去重，重复无害）。这样主库宕机切换时已确认的事件不丢；仍无法覆盖的是
网络分区等场景下旧主库在被降级前接受的写入（方案 11.2）。
"""

import asyncio
import logging
import os

import redis.asyncio as redis
from pydantic import BaseModel

from gw_contracts.events import CONTENT_STREAM, USAGE_STREAM
from gw_contracts.valkey import connect

logger = logging.getLogger("gateway_ext.publisher")

# 积压上限：近似裁剪，防止 worker 长时间停摆时打满 Valkey 内存。正常积压远低于此值
STREAM_MAXLEN = 1_000_000
# 内容消息远大于结算事件，上限更低；超出即丢弃最旧的内容，必须对积压告警（ADR-0016）
CONTENT_STREAM_MAXLEN = int(os.environ.get("GATEWAY_CONTENT_STREAM_MAXLEN", "100000"))

# 至少几个从库确认后才算发布成功；0 为不等待（单实例部署）
MIN_REPLICAS = int(os.environ.get("GATEWAY_VALKEY_MIN_REPLICAS", "0"))
WAIT_TIMEOUT_MS = int(os.environ.get("GATEWAY_VALKEY_WAIT_MS", "200"))
# 未获从库确认时的重发间隔：给 Sentinel 完成切换留出时间
REPLICATION_RETRY_DELAYS_S = (0.5, 2.0, 5.0)

_shared: "redis.Redis | None" = None


def _shared_client() -> "redis.Redis":
    global _shared
    if _shared is None:
        _shared = connect(os.environ.get("GATEWAY_VALKEY_URL", "redis://localhost:6379/0"))
    return _shared


class StreamPublisher:
    def __init__(
        self,
        stream: str,
        maxlen: int,
        client: "redis.Redis | None" = None,
        min_replicas: int | None = None,
    ) -> None:
        self._client = client
        self._stream = stream
        self._maxlen = maxlen
        self._min_replicas = MIN_REPLICAS if min_replicas is None else min_replicas

    async def publish(self, event: BaseModel) -> bool:
        """成功返回 True。失败只记日志不抛出：日志回调不能影响调用本身。"""
        call_id = getattr(event, "call_id", "?")
        payload = {"event": event.model_dump_json()}
        try:
            for delay in (*REPLICATION_RETRY_DELAYS_S, None):
                acked = await self._append(payload)
                if acked >= self._min_replicas:
                    return True
                if delay is None:
                    break
                await asyncio.sleep(delay)
        except Exception:
            logger.exception("failed to publish to %s call_id=%s", self._stream, call_id)
            return False
        logger.error(
            "published to %s call_id=%s but only %d/%d replicas acknowledged; "
            "the event may be lost if the master fails",
            self._stream,
            call_id,
            acked,
            self._min_replicas,
        )
        return False

    async def _append(self, payload: dict[str, str]) -> int:
        """XADD；需要从库确认时同一往返内追加 WAIT，返回确认的从库数。"""
        client = self._client or _shared_client()
        if self._min_replicas <= 0:
            await client.xadd(self._stream, payload, maxlen=self._maxlen, approximate=True)  # type: ignore[arg-type]
            return 0
        pipe = client.pipeline(transaction=False)
        pipe.xadd(self._stream, payload, maxlen=self._maxlen, approximate=True)  # type: ignore[arg-type]
        pipe.execute_command("WAIT", self._min_replicas, WAIT_TIMEOUT_MS)
        try:
            _, acked = await pipe.execute()
        except redis.ResponseError as exc:
            # 主库配置了 min-replicas-to-write：刚切换完、从库尚未重连时拒写，按未确认处理并重发
            if "NOREPLICAS" in str(exc):  # 管道里的错误文本带 "Command # n ... caused error:" 前缀
                return 0
            raise
        return int(acked)


class UsagePublisher(StreamPublisher):
    def __init__(
        self,
        client: "redis.Redis | None" = None,
        stream: str = USAGE_STREAM,
        min_replicas: int | None = None,
    ) -> None:
        super().__init__(stream, STREAM_MAXLEN, client, min_replicas)


class ContentPublisher(StreamPublisher):
    def __init__(
        self,
        client: "redis.Redis | None" = None,
        stream: str = CONTENT_STREAM,
        min_replicas: int | None = None,
    ) -> None:
        super().__init__(stream, CONTENT_STREAM_MAXLEN, client, min_replicas)
