"""结算事件 → 客户组织结算（PG 账本＋Valkey 退差）→ ClickHouse 用量明细。

消费循环见 stream_sink（至少一次投递）。每批先逐个结算客户组织事件（见 settlement），
再整批写 ClickHouse；任一步失败整批不确认、稍后重投。客户组织按网关预扣号结算，
ClickHouse 排序键包含该预扣号，重投沿用首次入账的调用号和发生时间。

部门只按冻结版本复算渠道成本，不入客户账本、不动余额或套餐。
"""

from datetime import UTC, datetime
from typing import Any

import redis.asyncio as redis

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import USAGE_STREAM, PrincipalKind, UsageEvent
from portal_worker.metrics import SETTLEMENT_DELAY
from portal_worker.settlement import DepartmentCost, Settled, Settler, cost_micros
from portal_worker.stream_sink import DEAD_LETTER_SUFFIX, StreamSink

__all__ = ["DEAD_LETTER_SUFFIX", "UsageSink", "cost_micros", "to_row"]


def to_row(event: UsageEvent, settled: Settled | DepartmentCost | None = None) -> dict[str, Any]:
    cost = cost_micros(event.response_cost) if event.response_cost is not None else None
    call_id, at = event.call_id, event.occurred_at
    if isinstance(settled, DepartmentCost):
        cost = settled.cost_micros
    elif settled is not None:
        call_id = settled.call_id or call_id
        at = settled.occurred_at or at
        if settled.cost_micros is not None:
            cost = settled.cost_micros
    if at.tzinfo is not None:
        at = at.astimezone(UTC)
    return {
        "call_id": call_id,
        "hold_id": event.hold_id or "",
        "occurred_at": at.isoformat(timespec="milliseconds").replace("+00:00", ""),
        "principal_kind": event.principal_kind.value,
        "principal_id": event.principal_id,
        "token_id": event.token_id,
        "project_id": event.project_id or "",
        "employee_id": event.employee_id or "",
        "model": event.model,
        "channel_id": event.channel_id,
        **event.usage.model_dump(),
        "cost_micros": cost if cost is not None else 0,
        "cost_reported": cost is not None,
        "bill_micros": settled.bill_micros if isinstance(settled, Settled) else None,
        "response_cost": event.response_cost,
        "price_version": settled.price_version if settled else event.price_version,
        "succeeded": event.succeeded,
        "duration_ms": event.duration_ms,
        "first_byte_ms": event.first_byte_ms,
        "usage_source": event.usage_source.value,
        "schema_version": event.schema_version,
    }


class UsageSink(StreamSink[UsageEvent]):
    def __init__(
        self,
        valkey: "redis.Redis",
        ch: ClickHouse,
        *,
        settler: Settler | None = None,
        stream: str = USAGE_STREAM,
        **kwargs: Any,
    ) -> None:
        super().__init__(valkey, stream=stream, **kwargs)
        self.ch = ch
        self.settler = settler

    def parse(self, raw: str) -> UsageEvent:
        return UsageEvent.model_validate_json(raw)

    async def write(self, items: list[UsageEvent]) -> int:
        rows = []
        for event in items:
            settled: Settled | DepartmentCost | None = None
            if event.principal_kind is PrincipalKind.CUSTOMER_ORG and self.settler is not None:
                settled = await self.settler.settle(event)
                SETTLEMENT_DELAY.observe(
                    max((datetime.now(UTC) - event.occurred_at).total_seconds(), 0.0)
                )
            elif self.settler is not None:
                settled = await self.settler.department_cost(event)
            rows.append(to_row(event, settled))
        await self.ch.insert("usage_event", rows)
        return len(rows)
