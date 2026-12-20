"""仅记录已结束请求的匿名汇总字段。进程重启或样本淘汰后不保留正文、令牌或身份。"""

import math
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Sample:
    path: str
    status: str
    stream: bool
    attempts: int
    fallback: bool
    elapsed: float
    overhead: float | None
    code: str
    cached: bool = False
    media_quantity: int = 0


samples: deque[Sample] = deque(maxlen=2048)


def summary() -> list[dict[str, Any]]:
    grouped: defaultdict[str, list[Sample]] = defaultdict(list)
    for row in samples:
        grouped[row.path].append(row)
    result = []
    for path, rows in sorted(grouped.items()):
        costs = sorted(r.overhead for r in rows if r.overhead is not None)
        result.append(
            {
                "path": path,
                "requests": len(rows),
                "media_quantity": sum(r.media_quantity for r in rows),
                "cache_hits": sum(r.cached for r in rows),
                "streamed": sum(r.stream for r in rows),
                "interrupted": sum(r.status == "interrupted" for r in rows),
                "failed": sum(not r.status.startswith("2") for r in rows),
                "fallbacks": sum(r.fallback for r in rows),
                "retries": sum(max(0, r.attempts - 1) for r in rows),
                "first_samples": len(costs),
                "overhead_p99_ms": round(costs[math.ceil(len(costs) * 0.99) - 1], 2)
                if costs
                else None,
                "mean_ms": round(sum(r.elapsed for r in rows) / len(rows), 2),
                "latest_error": next((r.code for r in reversed(rows) if r.code), ""),
            }
        )
    return result
