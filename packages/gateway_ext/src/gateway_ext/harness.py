"""服务端所选的调用入口只作为归属标签，不接受请求正文传入的计量标签。"""

from collections import deque
from contextvars import ContextVar
from typing import Literal

Access = Literal["mcp", "a2a", "agent"]
active: ContextVar[Access | None] = ContextVar("shuheng_harness", default=None)
samples: deque[tuple[Access, int, int]] = deque(maxlen=2048)


def labelled(tags: tuple[str, ...]) -> tuple[str, ...]:
    kind = active.get()
    if not kind or len(tags) >= 23:
        return tags
    return tuple(sorted({*tags, "gateway." + kind}))


def summary() -> list[dict[str, str | int]]:
    rows = []
    for kind in ("mcp", "a2a", "agent"):
        items = [(status, used) for code, status, used in samples if code == kind]
        if items:
            rows.append(
                {
                    "kind": kind,
                    "requests": len(items),
                    "failures": sum(code >= 400 for code, _ in items),
                    "tokens": sum(used for _, used in items),
                }
            )
    return rows
