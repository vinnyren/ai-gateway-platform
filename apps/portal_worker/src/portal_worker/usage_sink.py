"""结算事件 → ClickHouse 用量明细（P1：部门调用）。

Valkey Stream 消费组语义是「至少一次」：写入 ClickHouse 成功后才 XACK；进程在两者之间崩溃
会导致重复写入，由 usage_event 表按 call_id 去重。消息处理顺序：
  1. 启动时先处理本消费者名下未确认的消息（上次崩溃留下的）
  2. 周期性接管闲置过久的其他消费者的未确认消息（XAUTOCLAIM）
  3. 读取新消息
无法解析的消息转入死信流并确认，避免卡住整个消费组。

客户组织调用的售价重算、账本与退差在 P2 结算消费者中实现；本模块只写明细。
"""

import asyncio
import contextlib
import logging
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import redis.asyncio as redis
from pydantic import ValidationError

from gw_contracts.events import USAGE_STREAM, UsageEvent
from gw_domain.money import MICRO_PER_YUAN
from portal_worker.clickhouse import ClickHouse

logger = logging.getLogger("portal_worker.usage_sink")

DEAD_LETTER_SUFFIX = ":dead"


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


def _decode(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


class UsageSink:
    def __init__(
        self,
        valkey: "redis.Redis",
        ch: ClickHouse,
        *,
        group: str,
        consumer: str,
        stream: str = USAGE_STREAM,
        batch_size: int = 500,
        block_ms: int = 1000,
        claim_idle_ms: int = 300_000,
        retry_delay: float = 5.0,
    ) -> None:
        self.valkey = valkey
        self.ch = ch
        self.group = group
        self.consumer = consumer
        self.stream = stream
        self.batch_size = batch_size
        self.block_ms = block_ms
        self.claim_idle_ms = claim_idle_ms
        self.retry_delay = retry_delay

    async def ensure_group(self) -> None:
        try:
            await self.valkey.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def _handle(self, messages: list[tuple[Any, dict[Any, Any]]]) -> int:
        """写入一批消息并确认。返回写入的行数。ClickHouse 失败时抛出，消息保持未确认。"""
        if not messages:
            return 0
        rows, ack_ids, dead = [], [], []
        for message_id, fields in messages:
            ack_ids.append(message_id)
            raw = fields.get(b"event", fields.get("event"))
            try:
                rows.append(to_row(UsageEvent.model_validate_json(_decode(raw))))
            except (ValidationError, ValueError, TypeError) as exc:
                dead.append((message_id, raw, exc))
        if rows:
            await self.ch.insert("usage_event", rows)
        for message_id, raw, err in dead:
            logger.error("dead-lettering usage message %s: %s", _decode(message_id), err)
            await self.valkey.xadd(
                self.stream + DEAD_LETTER_SUFFIX,
                {
                    "message_id": _decode(message_id),
                    "event": _decode(raw) if raw is not None else "",
                    "error": str(err)[:500],
                },
            )
        await self.valkey.xack(self.stream, self.group, *ack_ids)
        return len(rows)

    async def drain_own_pending(self) -> int:
        """处理本消费者名下未确认的消息（如上次崩溃留下的）。"""
        total = 0
        while True:
            response: Any = await self.valkey.xreadgroup(
                self.group, self.consumer, {self.stream: "0"}, count=self.batch_size
            )
            messages = response[0][1] if response else []
            if not messages:
                return total
            total += await self._handle(messages)

    async def claim_stale(self) -> int:
        """接管其他消费者闲置过久的未确认消息并处理。"""
        total, start = 0, "0-0"
        while True:
            claimed: Any = await self.valkey.xautoclaim(
                self.stream,
                self.group,
                self.consumer,
                min_idle_time=self.claim_idle_ms,
                start_id=start,
                count=self.batch_size,
            )
            next_start, messages = claimed[0], claimed[1]
            total += await self._handle(messages)
            start = _decode(next_start)
            if start == "0-0":
                return total

    async def poll_once(self) -> int:
        response: Any = await self.valkey.xreadgroup(
            self.group,
            self.consumer,
            {self.stream: ">"},
            count=self.batch_size,
            block=self.block_ms,
        )
        messages = response[0][1] if response else []
        return await self._handle(messages)

    async def run(self, stop: asyncio.Event, claim_every: float = 60.0) -> None:
        """消费直到 stop 被设置。任何故障（含启动时 Valkey/ClickHouse 不可用）都退避重试。

        每次（重新）进入正常消费前，先处理本消费者名下未确认的消息，保证它们先于新消息写入。
        """
        loop = asyncio.get_running_loop()
        recovered = False
        next_claim = 0.0
        while not stop.is_set():
            try:
                if not recovered:
                    await self.ensure_group()
                    await self.drain_own_pending()
                    recovered = True
                if loop.time() >= next_claim:
                    await self.claim_stale()
                    next_claim = loop.time() + claim_every
                await self.poll_once()
            except Exception:  # 未确认的消息不会丢，退避后从恢复步骤重来
                logger.exception("usage sink iteration failed; retrying")
                recovered = False
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.retry_delay)
