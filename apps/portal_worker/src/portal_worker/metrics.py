"""portal_worker 指标（方案 11.1）：Streams 积压、结算延迟、价目偏差、内容归档积压、死信。

- Streams 积压：每个消费流的 lag（未读）与 pending（已读未确认）；内容归档积压即 content 流的积压
- 结算延迟：客户组织调用发生到结算入账的秒数
- 价目偏差：渠道有成本价时，自有价目复算的成本与 LiteLLM response_cost 相差超过 5% 的笔数
  （D3：response_cost 只作对账；偏差持续出现说明价目表或渠道成本价过期）
"""

import asyncio
import contextlib
import logging
from typing import Any

import redis.asyncio as redis
from prometheus_client import Counter, Gauge, Histogram

logger = logging.getLogger("portal_worker.metrics")

STREAM_LAG = Gauge("gw_stream_lag", "消费组尚未读取的消息数", ["stream"])
STREAM_PENDING = Gauge("gw_stream_pending", "消费组已读取、尚未确认的消息数", ["stream"])
STREAM_WRITTEN = Counter("gw_stream_written_total", "成功写入并确认的消息数", ["stream"])
STREAM_FAILURES = Counter("gw_stream_failures_total", "消费循环失败（退避重试）次数", ["stream"])
STREAM_DEAD_LETTERS = Counter("gw_stream_dead_letters_total", "转入死信流的消息数", ["stream"])
SETTLEMENT_DELAY = Histogram(
    "gw_settlement_delay_seconds",
    "客户组织调用发生到结算入账的耗时",
    buckets=(0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800),
)
COST_COMPARED = Counter(
    "gw_cost_compared_total", "按渠道成本价复算、且有 LiteLLM response_cost 可比对的结算笔数"
)
COST_DEVIATION = Counter(
    "gw_cost_deviation_total", "复算成本与 response_cost 相差超过 5% 的结算笔数"
)

DEVIATION_RATIO = 0.05


def compare_cost(cost_micros: int, response_cost_micros: int) -> None:
    COST_COMPARED.inc()
    tolerance = max(abs(response_cost_micros) * DEVIATION_RATIO, 1)
    if abs(cost_micros - response_cost_micros) > tolerance:
        COST_DEVIATION.inc()


def _s(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


async def sample_backlog(valkey: "redis.Redis", streams: list[str], group: str) -> None:
    for stream in streams:
        try:
            groups: Any = await valkey.xinfo_groups(stream)
        except redis.ResponseError:
            continue  # 流还不存在
        for g in groups:
            info = {_s(k): v for k, v in g.items()}
            if _s(info.get("name")) != group:
                continue
            STREAM_PENDING.labels(stream).set(int(info.get("pending") or 0))
            lag = info.get("lag")
            if lag is not None:  # 流被裁剪过时 Valkey 无法计算 lag，保留上次的值
                STREAM_LAG.labels(stream).set(int(lag))


async def run_periodic(
    valkey: "redis.Redis", streams: list[str], group: str, stop: asyncio.Event, interval: float
) -> None:
    while not stop.is_set():
        try:
            await sample_backlog(valkey, streams, group)
        except Exception:
            logger.exception("sampling stream backlog failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), interval)
