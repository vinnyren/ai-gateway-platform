"""单次入口共享时限。Router 仍负责候选选择和退避，供应商 SDK 不再另起重试。"""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from gateway_ext.billing import _reject
from gateway_ext.http_contract import current


@dataclass
class AttemptWindow:
    deadline: float
    terminal: Exception | None = None
    channels: set[str] = field(default_factory=set)
    active: str = ""
    source: str = ""

    @classmethod
    def begin(cls, router: Any, data: dict[str, Any]) -> "AttemptWindow | None":
        if router is None:
            return None
        settings = router.settings()
        values = settings.as_dict() if hasattr(settings, "as_dict") else {}
        timeout = (
            values.get("timeout")
            if isinstance(values, dict)
            else getattr(settings, "timeout", None)
        )
        if not isinstance(timeout, int | float) or not 0 < timeout <= 3600:
            return None
        ctx = current.get()
        end = (ctx.started if ctx else asyncio.get_running_loop().time()) + timeout
        if ctx and ctx.deadline:
            ctx.deadline.reschedule(end)
        return cls(deadline=end, source=str(data.get("model") or ""))

    def before(self, kwargs: dict[str, Any]) -> None:
        if self.terminal:
            raise self.terminal
        remaining = self.deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise _reject(504, "timeout", "请求总时限已用尽")
        per_call = kwargs.get("timeout")
        kwargs["timeout"] = (
            min(remaining, per_call)
            if isinstance(per_call, float | int) and per_call > 0
            else remaining
        )
        kwargs["max_retries"] = 0
        info = kwargs.get("model_info") or {}
        self.active = str(info.get("id") or "")
        if ctx := current.get():
            for field_name in ("metadata", "litellm_metadata"):
                meta = kwargs.get(field_name)
                if isinstance(meta, dict) and meta.get("model_info") == info:
                    target = meta.get("model_group")
                    if target and target != self.source:
                        ctx.fallback = True

    def failed(self, exc: Exception) -> None:
        status = getattr(exc, "status_code", None)
        if isinstance(status, int) and 400 <= status <= 599:
            if ctx := current.get():
                ctx.upstream_status = status
            if 400 <= status < 500 and status not in (408, 429):
                self.terminal = exc
        if self.active:
            self.channels.add(self.active)
