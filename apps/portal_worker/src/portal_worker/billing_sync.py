"""预扣副本的兜底（方案 5.5「异常兜底」）：PG 账本为权威，重算 Valkey 副本、补结算丢失的回调。

resync（每 balance_sync_interval_s 秒，全部客户组织）：
    先列出 Valkey 中各组织未结的预扣，再在一个 REPEATABLE READ 快照里读 PG 余额与其中已结算的预扣，
    交给 resync 脚本：副本 = PG 余额 − 仍未结的预扣，已结算的预扣一并收掉。
    PG 余额与「哪些预扣已入账」取自同一快照，所以不会把同一笔消费扣两次；与结算交错时最多让
    副本在一个周期内少扣一笔（下个周期纠正）。开户、冻结、调账、授信变化也由它带到网关。

sweep（每 hold_sweep_interval_s 秒）：处理已到期的预扣（回调超时未到）
    - PG 已结算（Valkey 退差那一步失败了）：按已入账金额补做退差
    - 否则按「令牌 key + call_id」查 LiteLLM SpendLogs：
      有用量 → 构造结算事件发回结算流，走正常结算；没有 → 释放预扣
    - 查询失败 → 推后重试
    释放后若迟到的回调又到了，结算按组织当前等级与当时生效的价目照常计费（见 settlement）。
"""

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.billing_state import DUE_KEY, AccountState, BillingState, Hold
from gw_contracts.events import (
    USAGE_STREAM,
    PrincipalKind,
    UsageEvent,
    has_usage,
    normalize_usage,
)
from gw_contracts.litellm_admin import LiteLLMAdmin

logger = logging.getLogger("portal_worker.billing_sync")

_BALANCES = text(
    "SELECT o.id, o.status, o.credit_limit_micros,"
    " coalesce(sum(a.balance_micros) FILTER (WHERE a.code = 'org_gifted'), 0) AS gifted,"
    " coalesce(sum(a.balance_micros) FILTER (WHERE a.code = 'org_paid'), 0) AS paid,"
    " coalesce(sum(a.balance_micros) FILTER (WHERE a.code = 'org_receivable'), 0) AS receivable"
    " FROM customer_org o LEFT JOIN ledger_account a ON a.customer_org_id = o.id"
    " GROUP BY o.id"
)


@dataclass(slots=True)
class SweepResult:
    refunded: int = 0  # PG 已结算，补做 Valkey 退差
    recovered: int = 0  # 从 SpendLogs 找回用量，已发回结算流
    released: int = 0  # 确认没有用量，释放
    deferred: int = 0  # 查询失败，推后重试


class BillingSync:
    def __init__(
        self,
        engine: AsyncEngine,
        valkey: "redis.Redis",
        litellm: LiteLLMAdmin | None,
        *,
        stream: str = USAGE_STREAM,
        retry_s: int = 300,
    ) -> None:
        self.engine = engine
        self.valkey = valkey
        self.state = BillingState(valkey)
        self.litellm = litellm
        self.stream = stream
        self.retry_s = retry_s

    async def resync_all(self) -> int:
        """用 PG 余额重建所有客户组织的 Valkey 副本，返回组织数。"""
        async with self.engine.connect() as conn:
            org_ids = [str(i) for i in await conn.scalars(text("SELECT id FROM customer_org"))]
        open_holds = {org: await self.state.open_holds(org) for org in org_ids}
        listed = [h for holds in open_holds.values() for h in holds]
        conn_ro = await self.engine.connect()
        try:
            conn_ro = await conn_ro.execution_options(isolation_level="REPEATABLE READ")
            async with conn_ro.begin():
                rows = list(await conn_ro.execute(_BALANCES))
                settled = set(
                    await conn_ro.scalars(
                        text("SELECT hold_id FROM usage_record WHERE hold_id = ANY(:ids)"),
                        {"ids": listed},
                    )
                )
        finally:
            await conn_ro.close()
        for row in rows:
            org = str(row.id)
            state = AccountState(
                status=str(row.status),
                gifted_micros=-int(row.gifted),  # 负债科目：客户视角余额 = −借方合计
                paid_micros=-int(row.paid),
                credit_room_micros=int(row.credit_limit_micros) - int(row.receivable),
                credit_limit_micros=int(row.credit_limit_micros),
            )
            done = [h for h in open_holds.get(org, []) if h in settled]
            await self.state.resync(org, state, done)
        return len(rows)

    async def sweep_due(self, now_ms: int | None = None, limit: int = 100) -> SweepResult:
        result = SweepResult()
        now = int(time.time() * 1000) if now_ms is None else now_ms
        for hold_id in await self.state.due_holds(now, limit):
            hold = await self.state.hold(hold_id)
            if hold is None:  # 已结算，只剩到期索引
                await self.valkey.zrem(DUE_KEY, hold_id)
                continue
            await self._sweep_one(hold, now, result)
        if result.recovered or result.released or result.deferred or result.refunded:
            logger.info("hold sweep: %s", result)
        return result

    async def _sweep_one(self, hold: Hold, now_ms: int, result: SweepResult) -> None:
        async with self.engine.connect() as conn:
            bill = await conn.scalar(
                text("SELECT bill_micros FROM usage_record WHERE hold_id = :h"),
                {"h": hold.hold_id},
            )
            key_hash = None
            with contextlib.suppress(ValueError):
                key_hash = await conn.scalar(
                    text("SELECT litellm_key_hash FROM api_token WHERE id = :t"),
                    {"t": uuid.UUID(hold.token_id)},
                )
        if bill is not None:
            await self.state.settle(hold.org_id, hold.hold_id, int(bill))
            result.refunded += 1
            return
        logs: list[dict[str, Any]] = []
        if self.litellm is not None and key_hash is not None and hold.call_id:
            try:
                logs = await self.litellm.spend_logs_for_call(str(key_hash), hold.call_id)
            except Exception:
                logger.exception("spend log lookup failed for hold %s", hold.hold_id)
                await self.valkey.zadd(DUE_KEY, {hold.hold_id: now_ms + self.retry_s * 1000})
                result.deferred += 1
                return
        event = _event_from_logs(hold, logs)
        if event is None:
            await self.state.release(hold.org_id, hold.hold_id)
            result.released += 1
            return
        await self.valkey.xadd(self.stream, {"event": event.model_dump_json()})
        # 结算会删除预扣；在那之前不再重复发
        await self.valkey.zadd(DUE_KEY, {hold.hold_id: now_ms + self.retry_s * 1000})
        result.recovered += 1


def _event_from_logs(hold: Hold, logs: list[dict[str, Any]]) -> UsageEvent | None:
    """在 SpendLogs 记录里找该调用的用量，构造与插件相同的结算事件。"""
    for log in logs:
        if hold.call_id not in (log.get("litellm_call_id"), log.get("request_id")):
            continue
        metadata = log.get("metadata") or {}
        usage_object = metadata.get("usage_object") if isinstance(metadata, dict) else None
        tokens = normalize_usage(
            usage_object
            or {
                "prompt_tokens": log.get("prompt_tokens"),
                "completion_tokens": log.get("completion_tokens"),
            }
        )
        if not has_usage(tokens):
            continue
        spend = log.get("spend")
        return UsageEvent(
            call_id=hold.call_id,
            principal_kind=PrincipalKind.CUSTOMER_ORG,
            principal_id=hold.org_id,
            token_id=hold.token_id,
            model=str(log.get("model_group") or log.get("model") or ""),
            channel_id=str(log.get("model_id") or ""),
            usage=tokens,
            response_cost=float(spend) if isinstance(spend, int | float) else None,
            price_version=hold.price_version,
            succeeded=log.get("status") != "failure",
            occurred_at=_parse_time(log.get("endTime")),
            hold_id=hold.hold_id,
        )
    return None


def _parse_time(value: Any) -> datetime:
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.now(UTC)


async def run_periodic(
    sync: BillingSync, stop: asyncio.Event, *, resync_interval: float, sweep_interval: float
) -> None:
    loop = asyncio.get_running_loop()
    next_resync = next_sweep = 0.0
    while not stop.is_set():
        now = loop.time()
        try:
            if now >= next_resync:
                await sync.resync_all()
                next_resync = now + resync_interval
            if now >= next_sweep:
                await sync.sweep_due()
                next_sweep = now + sweep_interval
        except Exception:
            # 网关继续用旧副本；到期时间不变，下一轮重试，不能拖垮结算消费
            logger.exception("billing sync failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=min(resync_interval, sweep_interval))
