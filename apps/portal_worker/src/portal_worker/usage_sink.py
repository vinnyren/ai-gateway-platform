"""结算事件 → ClickHouse 用量明细（P1：部门调用）。

消费循环见 stream_sink（至少一次投递）；重复写入由 usage_event 表按 call_id 去重。

客户组织调用的售价重算、账本与退差在 P2 结算消费者中实现；本模块只写明细。
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import redis.asyncio as redis

from gw_contracts.events import USAGE_STREAM, UsageEvent
from gw_domain.money import MICRO_PER_YUAN
from portal_worker.clickhouse import ClickHouse
from portal_worker.stream_sink import DEAD_LETTER_SUFFIX, StreamSink

__all__ = ["DEAD_LETTER_SUFFIX", "UsageSink", "cost_micros", "to_row"]


def cost_micros(response_cost: float | None) -> int:
    """LiteLLM 的 response_cost（元，按渠道成本价）→ 整数微元，四舍五入。

    P1 部门成本直接采用它：渠道成本价就注册在 model_info 中（方案 5.15）。
    float 只存在于这一边界，转换经 Decimal(str(x)) 避免二进制误差。
    """
    if response_cost is None:
        return 0
    return int((Decimal(str(response_cost)) * MICRO_PER_YUAN).quantize(0, ROUND_HALF_UP))


def to_row(event: UsageEvent) -> dict[str, Any]:
    return {
        "call_id": event.call_id,
        "occurred_at": event.occurred_at.isoformat(timespec="milliseconds").replace("+00:00", ""),
        "principal_kind": event.principal_kind.value,
        "principal_id": event.principal_id,
        "token_id": event.token_id,
        "project_id": event.project_id or "",
        "employee_id": event.employee_id or "",
        "model": event.model,
        "channel_id": event.channel_id,
        **event.usage.model_dump(),
        "cost_micros": cost_micros(event.response_cost),
        "bill_micros": None,
        "response_cost": event.response_cost,
        "price_version": event.price_version,
        "succeeded": event.succeeded,
        "usage_source": event.usage_source.value,
        "schema_version": event.schema_version,
    }


class UsageSink(StreamSink[dict[str, Any]]):
    def __init__(
        self,
        valkey: "redis.Redis",
        ch: ClickHouse,
        *,
        stream: str = USAGE_STREAM,
        **kwargs: Any,
    ) -> None:
        super().__init__(valkey, stream=stream, **kwargs)
        self.ch = ch

    def parse(self, raw: str) -> dict[str, Any]:
        return to_row(UsageEvent.model_validate_json(raw))

    async def write(self, items: list[dict[str, Any]]) -> int:
        await self.ch.insert("usage_event", items)
        return len(items)
