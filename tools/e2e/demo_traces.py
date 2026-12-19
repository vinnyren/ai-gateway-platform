"""本机演示专用。按合成用量生成关联尝试，以及不进入计费的拒绝和失败。"""

from collections.abc import Iterable, Iterator
from typing import Any


def demo_traces(rows: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for i, usage in enumerate(rows):
        base = {
            key: usage[key]
            for key in (
                "principal_kind",
                "principal_id",
                "token_id",
                "project_id",
                "employee_id",
                "model",
                "channel_id",
                "call_id",
                "duration_ms",
                "first_byte_ms",
                "occurred_at",
                "succeeded",
            )
        }
        base.update(
            request_id="demo-" + usage["call_id"],
            stream=bool(usage["first_byte_ms"]),
            target_model=usage["model"],
            upstream_version="demo-v2",
            error_code="" if usage["succeeded"] else "http_503",
        )
        retry = i % 11 == 0 and usage["succeeded"]
        if retry:
            yield base | dict(
                kind="attempt",
                attempt_id="1",
                sequence=1,
                stage="upstream",
                succeeded=False,
                error_code="http_429",
                channel_id="demo-primary",
                duration_ms=135,
                first_byte_ms=None,
            )
        base["sequence"] = 2 if retry else 1
        yield base | dict(
            kind="attempt",
            attempt_id="2" if retry else "1",
            stage="fallback" if retry else "upstream",
        )
        yield base | dict(kind="request", stage="complete" if usage["succeeded"] else "upstream")
        if i % 17 == 0:
            yield base | dict(
                kind="request",
                request_id=base["request_id"] + "-deny",
                call_id=base["call_id"] + "-deny",
                channel_id="",
                sequence=0,
                succeeded=False,
                stage="billing",
                duration_ms=3,
                first_byte_ms=None,
                error_code="budget_exceeded",
                upstream_version="",
            )
