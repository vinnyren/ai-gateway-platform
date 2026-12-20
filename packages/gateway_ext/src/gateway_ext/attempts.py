"""一次入口共用总预算，按部署尝试收紧 SDK 时限，禁止流中拼接其他回答。"""

import asyncio
import math
from dataclasses import dataclass, field
from typing import Any

import httpx

from gateway_ext.billing import _reject
from gateway_ext.circuit import Circuit
from gateway_ext.http_contract import current
from gw_contracts.admission import AdmissionLimits


def retryable(exc: BaseException) -> bool:
    status = getattr(exc, "status_code", None)
    if type(status) is int:
        return status in (408, 429) or 500 <= status <= 599
    return isinstance(exc, (TimeoutError, ConnectionError, httpx.TransportError)) or (
        "timeout" in type(exc).__name__.lower()
    )


@dataclass
class AttemptWindow:
    deadline: float
    terminal: Exception | None = None
    channels: set[str] = field(default_factory=set)
    active: str = ""
    source: str = ""
    limit: int = 8
    count: int = 0
    connect: float = 0
    circuit: Circuit | None = None
    released: bool = False

    @classmethod
    def begin(
        cls, router: Any, data: dict[str, Any], limits: AdmissionLimits | None = None
    ) -> "AttemptWindow | None":
        if router is None:
            return None
        settings = router.settings()
        values = settings.as_dict() if hasattr(settings, "as_dict") else {}
        values = values if isinstance(values, dict) else {}
        timeout = values.get("timeout", getattr(settings, "timeout", None))
        if not isinstance(timeout, int | float) or not 0 < timeout <= 3600:
            timeout = 600
        ctx = current.get()
        limits = limits or AdmissionLimits()
        start = ctx.started if ctx else asyncio.get_running_loop().time()
        end = start + timeout
        if ctx and ctx.deadline:
            first = limits.first_token_ms if data.get("stream") is True else 0
            ctx.deadline.reschedule(min(end, start + first / 1000) if first else end)
        cooldown = values.get("cooldown_time")
        return cls(
            deadline=end,
            source=str(data.get("model") or ""),
            limit=limits.max_attempts,
            connect=limits.connect_ms / 1000,
            circuit=Circuit(
                limits.breaker_samples,
                limits.breaker_percent,
                int(cooldown) if isinstance(cooldown, (int, float)) and cooldown > 0 else 5,
                math.ceil(timeout) + 1,
            )
            if limits.breaker_percent
            else None,
        )

    async def narrow(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        def channel(item: dict[str, Any]) -> str:
            return str((item.get("model_info") or {}).get("id") or "")

        if self.circuit and rows:
            allowed = await self.circuit.available([channel(d) for d in rows])
            rows = [d for d in rows if channel(d) in allowed]
        return rows

    def before(self, kwargs: dict[str, Any]) -> None:
        if self.terminal:
            raise self.terminal
        if self.released:
            raise _reject(502, "stream_interrupted", "流式输出已开始，不再重新发起调用")
        if self.count >= self.limit:
            raise _reject(503, "attempt_limit", "跨渠道尝试次数已用尽")
        remaining = self.deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise _reject(504, "timeout", "请求总时限已用尽")
        per_call = kwargs.get("timeout")
        seconds = (
            min(remaining, per_call)
            if isinstance(per_call, float | int) and per_call > 0
            else remaining
        )
        kwargs["timeout"] = (
            httpx.Timeout(seconds, connect=min(self.connect, seconds)) if self.connect else seconds
        )
        kwargs["max_retries"] = 0
        info = kwargs.get("model_info") or {}
        self.active = str(info.get("id") or "")
        self.count += 1
        if ctx := current.get():
            ctx.attempts = self.count
            ctx.upstream_started = asyncio.get_running_loop().time()
            for field_name in ("metadata", "litellm_metadata"):
                meta = kwargs.get(field_name)
                if isinstance(meta, dict) and meta.get("model_info") == info:
                    target = meta.get("model_group")
                    if target and target != self.source:
                        ctx.fallback = True

    def received(self) -> None:
        self.released = True
        if (ctx := current.get()) and ctx.first_upstream is None:
            ctx.first_upstream = asyncio.get_running_loop().time()
            if ctx.deadline and not ctx.deadline.expired():
                ctx.deadline.reschedule(self.deadline)

    def failed(self, exc: Exception) -> None:
        status = getattr(exc, "status_code", None)
        if not retryable(exc):
            self.terminal = exc
        if ctx := current.get():
            if isinstance(status, int) and 400 <= status <= 599:
                ctx.upstream_status = status
            ctx.retryable = retryable(exc)
            ctx.capture_error(exc)
        if self.active:
            self.channels.add(self.active)
