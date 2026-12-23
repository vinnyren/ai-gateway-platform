"""预扣副本的兜底（方案 5.5「异常兜底」）：PG 账本为权威，重算 Valkey 副本、补结算丢失的回调。

resync（每 balance_sync_interval_s 秒，全部客户组织）：
    同一快照里还读有效的套餐桶与窗口内的已结算用量、有限额的令牌与当日/当月/累计已结算消费，
    脚本据此整体重建计数（再叠加仍未结的预扣）；套餐购买、过期、限额变化也由它带到网关。
    先列出 Valkey 中各组织未结的预扣，再在一个 REPEATABLE READ 快照里读 PG 余额与其中已结算的预扣，
    交给 resync 脚本：副本 = PG 余额 − 仍未结的预扣，已结算的预扣一并收掉。
    对有团队或点数的组织，结算推进版本后丢弃在此前读取的快照，等待下次同步。
    其余组织在同步与结算交错时可能暂时少扣一笔，下个周期纠正。

sweep（每 hold_sweep_interval_s 秒）：处理已到期的预扣（回调超时未到）
    - PG 已结算（Valkey 退差那一步失败了）：按已入账金额补做退差
    - 否则按「令牌 key + call_id」查 LiteLLM SpendLogs：
      可计量（含按次调用） → 构造结算事件发回结算流，走正常结算；没有 → 释放预扣
    - 查询失败 → 推后重试
    释放后若迟到的回调又到了，结算按组织当前等级与当时生效的价目照常计费（见 settlement）。
"""

import asyncio
import contextlib
import logging
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from gw_contracts.billing_state import DUE_KEY, AccountState, BillingState, Hold
from gw_contracts.events import (
    USAGE_STREAM,
    PrincipalKind,
    Reservation,
    UsageEvent,
    is_metered_call,
    normalize_usage,
)
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.plans import Window, spend_fields, window_fields
from portal_worker.customer_management import project_customers
from portal_worker.point_sync import point_projection, record_holds

logger = logging.getLogger("portal_worker.billing_sync")

_BALANCES = text(
    "SELECT o.id, o.status, o.credit_limit_micros,"
    " coalesce(sum(a.balance_micros) FILTER (WHERE a.code = 'org_gifted'), 0) AS gifted,"
    " coalesce(sum(a.balance_micros) FILTER (WHERE a.code = 'org_paid'), 0) AS paid,"
    " coalesce(sum(a.balance_micros) FILTER (WHERE a.code = 'org_receivable'), 0) AS receivable"
    " FROM customer_org o LEFT JOIN ledger_account a ON a.customer_org_id = o.id"
    " GROUP BY o.id"
)


_PLAN_BUCKETS = text(
    "SELECT b.id, b.customer_org_id, b.models, b.unit, b.limit_value, b.window, s.expires_at"
    " FROM entitlement_bucket b JOIN plan_subscription s ON s.id = b.subscription_id"
    " WHERE s.starts_at <= :now AND s.expires_at > :now"
    " ORDER BY s.expires_at, s.created_at, b.position"
)
_PLAN_USAGE = text(
    "SELECT plan_bucket_id, plan_field, sum(plan_units) AS units FROM usage_record"
    " WHERE plan_bucket_id = ANY(:ids) GROUP BY plan_bucket_id, plan_field"
)
_TOKEN_LIMITS = text(
    "SELECT id, customer_org_id, limit_daily_micros, limit_monthly_micros, limit_total_micros,"
    " pruned_spend_micros FROM api_token WHERE customer_org_id IS NOT NULL AND status = 'ACTIVE'"
    " AND (limit_daily_micros IS NOT NULL OR limit_monthly_micros IS NOT NULL"
    " OR limit_total_micros IS NOT NULL)"
)
_TOKEN_SPEND = text(
    "SELECT token_id, spend_day, sum(CASE WHEN point_quote->>'wallet'='true' "
    " THEN (point_quote->>'sale_micros')::bigint ELSE bill_micros END) AS spent FROM usage_record"
    " WHERE token_id = ANY(:ids) GROUP BY token_id, spend_day"
)


@dataclass(slots=True)
class _OrgQuota:
    plans: list[dict[str, Any]] = field(default_factory=list)
    plan_usage: dict[str, dict[str, int]] = field(default_factory=dict)
    token_limits: dict[str, dict[str, int]] = field(default_factory=dict)
    token_spend: dict[str, dict[str, int]] = field(default_factory=dict)


async def _quotas(conn: AsyncConnection, now: datetime) -> dict[str, _OrgQuota]:
    """各组织有效的套餐桶与其窗口内的已结算用量、有限额的令牌与其已结算消费（PG 视角）。"""
    out: dict[str, _OrgQuota] = defaultdict(_OrgQuota)
    windows: dict[str, set[str]] = {}
    for b in await conn.execute(_PLAN_BUCKETS, {"now": now}):
        bucket_id, org = str(b.id), str(b.customer_org_id)
        out[org].plans.append(
            {
                "id": bucket_id,
                "models": list(b.models),
                "unit": b.unit,
                "limit": int(b.limit_value),
                "window": b.window,
                "exp": int(b.expires_at.timestamp() * 1000),
            }
        )
        out[org].plan_usage[bucket_id] = {}
        windows[bucket_id] = set(window_fields(Window(b.window), now)[1])
    owner = {b["id"]: org for org, q in out.items() for b in q.plans}
    if windows:
        for u in await conn.execute(_PLAN_USAGE, {"ids": [uuid.UUID(i) for i in windows]}):
            bucket_id = str(u.plan_bucket_id)
            if u.plan_field in windows[bucket_id]:  # 窗口外的时间片不再计入
                out[owner[bucket_id]].plan_usage[bucket_id][u.plan_field] = int(u.units)

    token_org: dict[str, str] = {}
    for t in await conn.execute(_TOKEN_LIMITS):
        token, org = str(t.id), str(t.customer_org_id)
        limits = {
            name: int(value)
            for name, value in (
                ("daily", t.limit_daily_micros),
                ("monthly", t.limit_monthly_micros),
                ("total", t.limit_total_micros),
            )
            if value is not None
        }
        out[org].token_limits[token] = limits
        # 已清理的明细里的消费（portal_api.retention）仍计入累计限额
        out[org].token_spend[token] = (
            {"all": int(t.pruned_spend_micros)} if t.pruned_spend_micros else {}
        )
        token_org[token] = org
    if token_org:
        today, this_month, _ = spend_fields(now)
        for r in await conn.execute(_TOKEN_SPEND, {"ids": list(token_org)}):
            spend = out[token_org[r.token_id]].token_spend[r.token_id]
            spent = int(r.spent)
            spend["all"] = spend.get("all", 0) + spent
            if r.spend_day is None:
                continue
            day, month, _ = spend_fields(r.spend_day)
            if day == today:
                spend[day] = spend.get(day, 0) + spent
            if month == this_month:
                spend[month] = spend.get(month, 0) + spent
    return out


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

    async def resync_all(self, now: datetime | None = None) -> int:
        """用 PG 重建所有客户组织的 Valkey 副本（余额、套餐桶、令牌限额与计数），返回组织数。"""
        now = now or datetime.now(UTC)
        async with self.engine.connect() as conn:
            org_ids = [str(i) for i in await conn.scalars(text("SELECT id FROM customer_org"))]
        generations = (
            await self.valkey.mget(["gw:pointsgen:" + o for o in org_ids]) if org_ids else []
        )
        stamps = {o: str(int(g or 0)) for o, g in zip(org_ids, generations, strict=True)}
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
                quotas = await _quotas(conn_ro, now)
                point_rules = await point_projection(conn_ro, now)
                customers = await project_customers(conn_ro, now)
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
            q = quotas.get(org, _OrgQuota())
            points = point_rules.get(org)
            customer = customers.get(org)
            guarded = bool(points) or (customer is not None and "members" in customer)
            synced = await self.state.resync(
                org,
                state,
                done,
                plans=q.plans,
                plan_usage=q.plan_usage,
                token_limits=q.token_limits,
                token_spend=q.token_spend,
                customer=customer,
                points=points,
                generation=stamps.get(org) if guarded else None,
            )
            if synced and points:
                await record_holds(self.engine, self.state, org, points["revision"], now)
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
            recorded = (
                await conn.execute(
                    text(
                        "SELECT bill_micros, plan_units, point_quote, settle_key FROM usage_record "
                        " WHERE hold_id = :h"
                    ),
                    {"h": hold.hold_id},
                )
            ).first()
            debits = {}
            if recorded and hold.point_holds is not None:
                debits = {
                    e.batch: -e.units
                    for e in await conn.execute(
                        text("SELECT batch,units FROM point_entry WHERE org=:org AND key=:key"),
                        {"org": uuid.UUID(hold.org_id), "key": recorded.settle_key},
                    )
                }
            key_hash = None
            with contextlib.suppress(ValueError):
                key_hash = await conn.scalar(
                    text("SELECT litellm_key_hash FROM api_token WHERE id = :t"),
                    {"t": uuid.UUID(hold.token_id)},
                )
        if recorded is not None:
            await self.state.settle(
                hold.org_id,
                hold.hold_id,
                int(recorded.bill_micros),
                int(recorded.plan_units),
                point_debits=debits,
                point_spend=(recorded.point_quote or {}).get("sale_micros", 0),
            )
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
        if not is_metered_call(
            tokens, log.get("call_type"), succeeded=log.get("status") == "success"
        ):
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
            reservation=Reservation(
                tier=hold.tier,
                created_ms=hold.created_ms,
                budget_team_id=hold.budget_team_id,
                billing_tags=hold.billing_tags,
                plan_bucket_id=hold.plan_bucket_id,
                plan_field=hold.plan_field,
                point_holds=hold.point_holds,
                addon_first=hold.addon_first,
                bundle=hold.bundle,
            ),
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
