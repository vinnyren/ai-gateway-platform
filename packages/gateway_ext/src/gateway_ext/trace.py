"""逐次记录 Router 部署和代理最终结果。身份只来自门户签发的 key。"""

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Callable, Mapping
from contextvars import Context
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from litellm.proxy._types import ProxyException

from gateway_ext.http_contract import current
from gateway_ext.metrics import TRACE_DROPPED
from gateway_ext.publisher import STREAM_MAXLEN, StreamPublisher
from gateway_ext.usage import token_principal
from gw_contracts.request_trace import TRACE_STREAM, RequestTrace

logger = logging.getLogger("gateway_ext.trace")
MAX_PENDING_TRACES = 4096


class TracePublisher:
    """热路径只调度写入，不能让 Valkey 故障或 WAIT 退避延迟正常响应和重试。"""

    def __init__(self, publisher: StreamPublisher | None = None) -> None:
        self.publisher = publisher or StreamPublisher(TRACE_STREAM, STREAM_MAXLEN)
        self.pending: set[asyncio.Task[None]] = set()

    def __call__(self, event: RequestTrace) -> None:
        if len(self.pending) >= MAX_PENDING_TRACES:
            TRACE_DROPPED.inc()
            return
        task = asyncio.create_task(self._publish(event), context=Context())
        self.pending.add(task)
        task.add_done_callback(self.pending.discard, context=Context())

    async def drain(self) -> None:
        await asyncio.gather(*self.pending, return_exceptions=True)

    async def _publish(self, event: RequestTrace) -> None:
        try:
            if not await self.publisher.publish(event):
                TRACE_DROPPED.inc()
        except Exception:
            TRACE_DROPPED.inc()
            logger.error("request trace publish failed request_id=%s", event.request_id)


def _identifier(value: object) -> str:
    if isinstance(value, str) and re.fullmatch(r"[\w.:/@+-]{1,256}", value):
        return value
    return ""


def failure_code(exc: BaseException) -> str:
    if isinstance(exc, asyncio.CancelledError | GeneratorExit):
        return "client_disconnected"
    if isinstance(exc, ProxyException) and re.fullmatch(r"[a-z_]{1,64}", str(exc.type)):
        return str(exc.type)
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "timeout"
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and 400 <= status <= 599:
        return f"http_{status}"
    return "connection_error" if isinstance(exc, ConnectionError) else "internal_error"


def _elapsed(start: float) -> int:
    return min(round((time.monotonic() - start) * 1000), 2**32 - 1)


@dataclass
class Attempt:
    channel: str
    target: str
    version: str
    stage: str
    started: float = field(default_factory=time.monotonic)
    first_byte_ms: int | None = None
    finished: bool = False


@dataclass
class Trace:
    """Router 创建的子任务继承同一个请求对象，流式尝试由代理迭代器收尾。"""

    publish: Callable[[RequestTrace], None]
    identity: dict[str, Any]
    started: float = field(default_factory=time.monotonic)
    sequence: int = 0
    last: Attempt | None = None
    first_byte_ms: int | None = None
    finished: bool = False

    @classmethod
    def begin(
        cls, publish: Callable[[RequestTrace], None], auth: Any, data: dict[str, Any]
    ) -> "Trace | None":
        key = getattr(auth, "metadata", None)
        if not isinstance(key, dict) or (principal := token_principal(key)) is None:
            return None
        return cls(
            publish,
            dict(
                request_id=ctx.request_id if (ctx := current.get()) else uuid.uuid4().hex,
                call_id=_identifier(data.get("litellm_call_id")),
                model=_identifier(data.get("model")),
                principal_kind=principal[0],
                principal_id=principal[1],
                token_id=str(key["token_id"]),
                project_id=str(key.get("project_id") or ""),
                employee_id=str(key.get("employee_id") or ""),
                stream=data.get("stream") is True,
            ),
        )

    def deploy(self, data: Mapping[str, Any]) -> None:
        info = data.get("model_info")
        if self.finished or not isinstance(info, dict) or not info.get("id"):
            return
        # 通用端点用 litellm_metadata。只取与所选部署一致的路由信息。
        target = self.identity["model"]
        for key in ("metadata", "litellm_metadata"):
            meta = data.get(key)
            if isinstance(meta, dict) and meta.get("model_info") == info:
                target = _identifier(meta.get("model_group")) or target
                break
        stage = "upstream"
        if self.last:
            # 流中断后 Router 可能直接发起下一次部署，未触发失败钩子。
            self.end_attempt("stream_interrupted")
            stage = "retry" if target == self.last.target else "fallback"
        self.sequence += 1
        self.last = Attempt(_identifier(info["id"]), target, _identifier(data.get("model")), stage)

    @staticmethod
    def cached(data: Mapping[str, Any], response: Any) -> bool:
        details = getattr(data.get("litellm_logging_obj"), "caching_details", None)
        hidden = getattr(response, "_hidden_params", None)
        return any(isinstance(d, dict) and d.get("cache_hit") is True for d in (details, hidden))

    def check_cache(self, data: Mapping[str, Any], response: Any) -> None:
        # LiteLLM 在部署预钩子之后查缓存。完整命中时没有真正执行部署。
        if self.last and not self.last.finished and self.cached(data, response):
            self.sequence -= 1
            self.last = None

    def upstream_chunk(self) -> None:
        if self.last and self.last.first_byte_ms is None:
            self.last.first_byte_ms = _elapsed(self.last.started)

    def released_chunk(self) -> None:
        if self.first_byte_ms is None:
            self.first_byte_ms = _elapsed(self.started)

    def end_attempt(self, error: str = "") -> None:
        if self.last and not self.last.finished:
            self.last.finished = True
            self._emit(self.last.stage, error, self.last)

    def finish(self, stage: str, error: str = "") -> None:
        if not self.finished:
            self.finished = True
            self.end_attempt(error)
            self._emit(stage, error)

    def _emit(self, stage: str, error: str, attempt: Attempt | None = None) -> None:
        try:
            self.publish(
                RequestTrace(
                    **self.identity,
                    kind="attempt" if attempt else "request",
                    attempt_id=uuid.uuid4().hex if attempt else "",
                    sequence=self.sequence,
                    channel_id=self.last.channel if self.last else "",
                    target_model=self.last.target if self.last else "",
                    upstream_version=self.last.version if self.last else "",
                    occurred_at=datetime.now(UTC),
                    duration_ms=None
                    if stage == "admission"
                    else _elapsed(attempt.started if attempt else self.started),
                    first_byte_ms=attempt.first_byte_ms if attempt else self.first_byte_ms,
                    stage=stage,
                    succeeded=not error,
                    error_code=error,
                )
            )
        except Exception:
            TRACE_DROPPED.inc()
            logger.error("request trace dropped request_id=%s", self.identity["request_id"])
