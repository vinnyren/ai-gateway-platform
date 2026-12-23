"""客户组织调用的结算：复算售价 → PG 账本入账 → Valkey 退差（方案 5.5、ADR-0008）。

一次结算（每个事件）：
1. 价目：优先用预扣时记下的价目版本与价格等级（Valkey 中的预扣记录，网关写入、客户端无法伪造）；
   预扣已释放时从计量事件恢复原始等级与套餐，仅存量事件按发生时版本和当前等级回退
2. 售价按 gw_domain 复算；成本价按渠道成本价复算，渠道未定价时退回 LiteLLM 的 response_cost
3. 预扣记在套餐桶上：按桶的计量单位记实际用量，不从余额扣（bill_micros 为 0）
4. 同一 PG 事务：账本消费（幂等键 usage:<预扣 id>）＋ usage_record（同一幂等键唯一），
   记下套餐桶用量与令牌限额计数所属的自然日（预扣发生的那天）
5. 提交后 Valkey settle：退回预扣、扣实际金额、修正套餐桶与令牌消费计数
   （以 usage_record 中已入账的值为准）

任何一步失败都抛出，整批消息不确认、稍后重投；PG 与 Valkey 两侧都幂等，重放安全。
模型在结算时未上架（不应发生，预扣时已拒绝）：不计费、记 unpriced 并告警，预扣照常释放。
"""

import json
import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from gw_contracts import ledger_store, point_store
from gw_contracts.billing_state import BillingState, Hold
from gw_contracts.bundles import Stage, review
from gw_contracts.events import PrincipalKind, Reservation, UsageEvent, hold_settle_key
from gw_contracts.price_release import effective_version
from gw_domain.money import MICRO_PER_YUAN
from gw_domain.plans import Unit, actual_units, billing_date, from_ms
from gw_domain.price_book import PriceBook
from gw_domain.pricing import Usage, compute_amount
from portal_worker import metrics

logger = logging.getLogger("portal_worker.settlement")

ACTOR = "portal_worker"


def settle_key(event: UsageEvent) -> str:
    """结算幂等键。没有预扣 id 的客户调用（不应发生）按 call_id 兜底。"""
    return hold_settle_key(event.hold_id) if event.hold_id else f"usage:call:{event.call_id}"


@dataclass(frozen=True, slots=True)
class Settled:
    bill_micros: int  # 从余额扣的金额；套餐覆盖的调用为 0
    cost_micros: int | None
    price_version: int | None
    plan_units: int = 0
    # 兜底查单与正常回调可能给出不同的时间或调用号，重投沿用 PG 首次入账的排序键。
    call_id: str | None = None
    occurred_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DepartmentCost:
    price_version: int | None
    cost_micros: int | None


def _channel_cost(event: UsageEvent, book: PriceBook | None, usage: Usage) -> int | None:
    rule = book.cost_rule(event.channel_id) if book else None
    response = _response_cost_micros(event.response_cost)
    if rule is None:
        return response
    cost = compute_amount(rule, usage)
    if response is not None:
        metrics.compare_cost(cost, response)
    return cost


class Settler:
    def __init__(
        self,
        engine: AsyncEngine,
        valkey: "redis.Redis",
        *,
        trial_point_orgs: frozenset[uuid.UUID] = frozenset(),
    ) -> None:
        # 仅用于隔离测试台的显式白名单。生产启动路径不传入该参数。
        self.trial_point_orgs = trial_point_orgs
        self.engine = engine
        self.state = BillingState(valkey)
        self._books: dict[int, PriceBook] = {}

    async def _book(self, conn: AsyncConnection, version: int) -> PriceBook | None:
        if version not in self._books:
            content = await conn.scalar(
                text("SELECT content FROM price_book WHERE version = :v"), {"v": version}
            )
            if content is None:
                return None
            self._books[version] = PriceBook.parse(content)  # 版本不可变，可以一直缓存
        return self._books[version]

    async def _fallback_version(
        self,
        conn: AsyncConnection,
        at: datetime,
        *,
        customer: bool = True,
        org: uuid.UUID | None = None,
    ) -> int | None:
        version = await effective_version(conn, org, at)
        if version is None and customer:  # 调用早于第一个版本（时钟偏差）：用最早的版本
            version = await conn.scalar(text("SELECT min(version) FROM price_book"))
        return None if version is None else int(version)

    async def department_cost(self, event: UsageEvent) -> DepartmentCost:
        """只查渠道成本。旧事件和快照不可用时取调用发生前已发布的版本。"""
        assert event.principal_kind is PrincipalKind.DEPARTMENT
        version = event.price_version
        if version is None or version not in self._books:
            async with self.engine.connect() as conn:
                if version is None:
                    version = await self._fallback_version(conn, event.occurred_at, customer=False)
                if version is not None and await self._book(conn, version) is None:
                    logger.error("department price version %s missing", version)
                    return DepartmentCost(version, None)
        book = self._books.get(version) if version is not None else None
        return DepartmentCost(
            version, _channel_cost(event, book, Usage(**event.usage.model_dump()))
        )

    async def settle(self, event: UsageEvent) -> Settled | None:
        """结算一个客户组织事件；组织不存在时返回 None（记错误、不入账）。"""
        assert event.principal_kind is PrincipalKind.CUSTOMER_ORG
        org_id = uuid.UUID(event.principal_id)
        hold = await self.state.hold(event.hold_id) if event.hold_id else None
        foreign = hold is not None and hold.org_id != event.principal_id
        if foreign:
            logger.error("hold %s belongs to another org; ignoring it", event.hold_id)
            hold = None
        key = settle_key(event)
        async with self.engine.begin() as conn:
            org = (
                await conn.execute(
                    text(
                        "SELECT price_tier, credit_limit_micros FROM customer_org"
                        " WHERE id = :id FOR SHARE"
                    ),
                    {"id": org_id},
                )
            ).first()
            if org is None:
                logger.error("usage for unknown customer org %s call=%s", org_id, event.call_id)
                return None
            basis = hold or event.reservation
            point_payment = basis is not None and basis.point_holds is not None
            if org_id in self.trial_point_orgs or point_payment:
                await point_store.lock(conn, org_id)
            done = (
                await conn.execute(
                    text(
                        "SELECT customer_org_id, bill_micros, cost_micros, price_version,"
                        " plan_units, call_id, occurred_at"
                        " FROM usage_record WHERE settle_key = :key"
                    ),
                    {"key": key},
                )
            ).first()
            if done is not None:  # 重投：已结算，只需补做 Valkey 退差
                if done.customer_org_id != org_id:
                    logger.error("settlement %s belongs to another org", key)
                    return None
                settled = Settled(
                    done.bill_micros,
                    done.cost_micros,
                    done.price_version,
                    done.plan_units,
                    done.call_id,
                    done.occurred_at,
                )
            else:
                settled = await self._settle_in_pg(conn, event, key, org, hold)
            debits: dict[str, int] = {}
            point_spend = 0
            if point_payment:
                debits = {
                    e.batch: -e.units
                    for e in await conn.execute(
                        text("SELECT batch,units FROM point_entry WHERE org=:org AND key=:key"),
                        {"org": org_id, "key": key},
                    )
                }
                point_spend = int(
                    await conn.scalar(
                        text(
                            "SELECT point_quote->>'sale_micros' FROM usage_record "
                            "WHERE settle_key=:key"
                        ),
                        {"key": key},
                    )
                    or 0
                )
        if event.hold_id and not foreign and point_payment:
            await self.state.settle(
                event.principal_id,
                event.hold_id,
                settled.bill_micros,
                settled.plan_units,
                point_debits=debits,
                point_spend=point_spend,
            )
        elif event.hold_id and not foreign:
            await self.state.settle(
                event.principal_id, event.hold_id, settled.bill_micros, settled.plan_units
            )
        return settled

    async def _settle_in_pg(
        self, conn: AsyncConnection, event: UsageEvent, key: str, org: Any, hold: Hold | None
    ) -> Settled:
        basis = hold or event.reservation
        if basis is not None:
            version: int | None = hold.price_version if hold else event.price_version
            tier: str = basis.tier
        else:
            version = await self._fallback_version(
                conn, event.occurred_at, org=uuid.UUID(event.principal_id)
            )
            tier = org.price_tier
        book = await self._book(conn, version) if version is not None else None
        usage = Usage(**event.usage.model_dump())
        rule = book.sell_rule(event.model, tier, event.principal_id) if book else None
        bill = book.billing.amount(rule, usage, event.succeeded) if book and rule else 0
        cost = _channel_cost(event, book, usage)
        bundle = basis.bundle if basis else None
        if bundle:
            if not book or not rule or not rule.per_request:
                raise ValueError("组合定价证据不完整")
            bill = bundle.sale(rule.per_request, event.succeeded)
            stages, member_cost = bundle.costs(book)
            stages.append(
                Stage(
                    model=event.model,
                    channel=event.channel_id,
                    usage=usage,
                    produced=event.succeeded,
                    cost_micros=cost if event.succeeded else 0,
                )
            )
            cost = (
                member_cost + ((cost or 0) if event.succeeded else 0)
                if member_cost is not None and (cost is not None or not event.succeeded)
                else None
            )
            fixed = rule.per_request
            bundle_sale = bill
        response_cost = _response_cost_micros(event.response_cost)
        if rule is None:
            logger.error(
                "unpriced customer usage: model=%s tier=%s version=%s call=%s",
                event.model,
                tier,
                version,
                event.call_id,
            )
        plan_unit = await self._plan_unit(conn, basis, event.principal_id)
        plan_units = 0
        bucket_id = field = None
        if plan_unit is not None and basis is not None:
            bucket_id, field = (
                uuid.UUID(str(basis.plan_bucket_id)),
                basis.plan_field,
            )  # 预扣记在套餐桶上：按桶的计量单位记用量，不从余额扣
            if (not bundle or bill > 0) and (
                not book or not book.billing.waived(usage, event.succeeded)
            ):
                plan_units = actual_units(plan_unit, list_micros=bill, usage=usage)
            bill = 0
        budget_at = from_ms(basis.created_ms) if basis else event.occurred_at
        spend_day = billing_date(budget_at)
        quote = (
            book.points.convert(
                bill,
                model=event.model,
                channel=event.channel_id,
                group=tier,
                at=budget_at,
                tokens=usage.total_tokens,
            )
            if book and rule
            else None
        )
        txn_id = None
        org_id = uuid.UUID(event.principal_id)
        snapshot = asdict(quote) if quote else None
        if (
            (org_id in self.trial_point_orgs or (basis and basis.point_holds is not None))
            and plan_unit is None
            and quote
            and snapshot
            and version is not None
        ):
            await point_store.consume(
                conn,
                org_id,
                key,
                version,
                quote,
                event.model,
                usage.total_tokens,
                budget_at,
                bundle=bundle,
                reserved=basis.point_holds if basis else None,
                addon_first=basis.addon_first if basis else False,
                usage=event.usage.model_dump(),
                group=tier,
                channel=event.channel_id,
                succeeded=event.succeeded,
            )
            snapshot["wallet"] = True
            bill = 0
        elif bill > 0:
            posted = await ledger_store.consume(
                conn,
                uuid.UUID(event.principal_id),
                org.credit_limit_micros,
                bill,
                idempotency_key=key,
                actor=ACTOR,
                memo=f"{event.model} {event.call_id}",
            )
            txn_id = posted.txn_id
        await conn.execute(
            text(
                "INSERT INTO usage_record (settle_key, call_id, hold_id, customer_org_id,"
                " token_id, model, channel_id, usage, usage_source, succeeded, price_version,"
                " price_tier, unpriced, bill_micros, cost_micros, response_cost_micros,"
                " ledger_txn_id, plan_bucket_id, plan_field, plan_units, spend_day,"
                " occurred_at, budget_at, budget_team_id, billing_tags, point_quote)"
                " VALUES (:key, :call, :hold, :org, :token, :model, :channel,"
                " CAST(:usage AS jsonb), :source, :ok, :version, :tier, :unpriced, :bill, :cost,"
                " :response_cost, :txn, :bucket, :field, :units, :day, :at,"
                " :budget_at, :budget_team, :tags, CAST(:points AS jsonb))"
            ),
            {
                "key": key,
                "call": event.call_id,
                "hold": event.hold_id,
                "org": uuid.UUID(event.principal_id),
                "token": event.token_id,
                "model": event.model,
                "channel": event.channel_id,
                "usage": event.usage.model_dump_json(),
                "source": event.usage_source.value,
                "ok": event.succeeded,
                "version": version,
                "tier": tier,
                "unpriced": rule is None,
                "bill": bill,
                "cost": cost,
                "response_cost": response_cost,
                "txn": txn_id,
                "bucket": bucket_id,
                "field": field,
                "units": plan_units,
                "day": spend_day,
                "budget_at": budget_at,
                "budget_team": uuid.UUID(basis.budget_team_id)
                if basis and basis.budget_team_id
                else None,
                "tags": list(basis.billing_tags) if basis else [],
                "points": json.dumps(snapshot) if snapshot else None,
                "at": event.occurred_at,
            },
        )
        if bundle:
            revenue = (
                None
                if plan_unit
                else (quote.micros if quote and snapshot and snapshot.get("wallet") else bill)
            )
            mode = (
                "套餐" if plan_unit else ("点点" if snapshot and snapshot.get("wallet") else "现金")
            )
            warning, suggested = review(revenue, cost, bundle.threshold_bps, fixed, bundle_sale)
            if warning:
                logger.warning("bundle settlement alert: %s %s %s", event.model, key, warning)
            await conn.execute(
                text("""
                INSERT INTO bundle_settlement(settle_key,model,version,price_version,at,mode,
                    fixed_micros,sale_micros,revenue_micros,cost_micros,threshold_bps,stages,
                    warning,proposed_micros)
                VALUES(:key,:model,:spec,:version,:at,:mode,:fixed,:sale,:revenue,:cost,
                    :threshold,cast(:stages AS jsonb),:warning,:proposal)
            """),
                {
                    "key": key,
                    "model": event.model,
                    "spec": bundle.version,
                    "version": version,
                    "at": budget_at,
                    "mode": mode,
                    "fixed": fixed,
                    "sale": bundle_sale,
                    "revenue": revenue,
                    "cost": cost,
                    "threshold": bundle.threshold_bps,
                    "warning": warning,
                    "proposal": suggested,
                    "stages": json.dumps([s.model_dump(mode="json") for s in stages]),
                },
            )
        return Settled(bill, cost, version, plan_units, event.call_id, event.occurred_at)

    @staticmethod
    async def _plan_unit(
        conn: AsyncConnection, hold: Hold | Reservation | None, org_id: str
    ) -> Unit | None:
        if hold is None or hold.plan_bucket_id is None:
            return None
        unit = await conn.scalar(
            text("SELECT unit FROM entitlement_bucket WHERE id = :id AND customer_org_id = :org"),
            {"id": uuid.UUID(hold.plan_bucket_id), "org": uuid.UUID(org_id)},
        )
        if unit is None or not hold.plan_field:
            # 无法确认权益归属时保留待处理消息，不能静默扣用其他客户或现金余额。
            raise ValueError("unresolved plan reservation")
        return Unit(unit)


def cost_micros(response_cost: float | None) -> int:
    """LiteLLM 的 response_cost（元，按渠道成本价）→ 整数微元，四舍五入。

    float 只存在于这一边界，转换经 Decimal(str(x)) 避免二进制误差。
    """
    if response_cost is None:
        return 0
    return int((Decimal(str(response_cost)) * MICRO_PER_YUAN).quantize(0, ROUND_HALF_UP))


def _response_cost_micros(response_cost: float | None) -> int | None:
    return None if response_cost is None else cost_micros(response_cost)
