"""门户库的留存清理（方案 11.3）。

prune_usage_records：客户组织调用的结算记录（usage_record）只在 PG 留近 N 天（默认 90），
历史在 ClickHouse usage_event（含 bill_micros 与 price_version），13 个月后归档到对象存储
（portal_worker.usage_archive，索引为 usage_archive_call）。删除前按客户组织和网关预扣号逐笔确认
留存。调用号可能重复，缺少预扣号的历史记录保留并告警。还有两类读者依赖这张表，删除时一并处理：

- 令牌累计限额按令牌的全部已结算消费计数：删除的消费在同一事务里累加到
  ``api_token.pruned_spend_micros``，billing_sync 重建计数时把它加回「累计」。
- 套餐额度桶按订阅期内的全部用量计数：订阅仍有效的套餐用量不删，过期后再删。

月结账单的按模型汇总在出账时已存入账单（``monthly_statement.usage_summary``），不再依赖明细。

prune_moderation_events：内容安全命中记录（不含正文）留 N 个月（默认 6），冻结判断只看 24 小时内。

两者都分批、幂等，每批一个事务，删除与审计同一事务。
"""

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import Date, bindparam, delete, exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import ColumnElement

from gw_contracts import retention_hold
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import PrincipalKind, hold_settle_key
from portal_api import audit
from portal_api.content import retention_cutoff
from portal_api.models import (
    EntitlementBucket,
    ModerationEvent,
    PlanSubscription,
    UsageRecord,
)

logger = logging.getLogger("portal_api.retention")

SYSTEM_ACTOR = audit.Actor(subject="system:retention", realm="system")

USAGE_RECORD_DAYS = 90
# 令牌月限额、月结账单都要读本月（及上月）的明细，留存天数不能短于此
MIN_USAGE_RECORD_DAYS = 40
MODERATION_MONTHS = 6
_MISSING_SAMPLE_SIZE = 5

_ADD_PRUNED_SPEND = text(
    "UPDATE api_token SET pruned_spend_micros = pruned_spend_micros + :spent"
    " WHERE id::text = :token"
)


def _array_literal(values: list[str]) -> str:
    """ClickHouse Array(String) 服务端参数的取值写法。"""
    quoted = (v.replace("\\", "\\\\").replace("'", "\\'") for v in values)
    return "[" + ",".join(f"'{v}'" for v in quoted) + "]"


async def _in_clickhouse(ch: ClickHouse, hold_ids: list[str]) -> set[tuple[str, str]]:
    """明细或归档索引中已留存的 (客户组织, 预扣号)。未结算的事件不作为凭证。"""
    if not hold_ids:
        return set()
    rows = await ch.query(
        "SELECT principal_id, hold_id FROM usage_event FINAL"
        " PREWHERE principal_kind = {kind:String} AND hold_id IN {ids:Array(String)}"
        " WHERE bill_micros IS NOT NULL"
        " UNION DISTINCT"
        " SELECT principal_id, hold_id FROM usage_archive_call"
        " WHERE hold_id IN {ids:Array(String)}",
        params={"kind": PrincipalKind.CUSTOMER_ORG.value, "ids": _array_literal(hold_ids)},
    )
    return {(r["principal_id"], r["hold_id"]) for r in rows}


@dataclass(slots=True)
class UsagePruneReport:
    cutoff: datetime
    deleted: int = 0
    # 无法确认已留存的结算键：保留不删，非零退出告警。只保存样本，避免旧数据积压耗尽内存。
    missing_count: int = 0
    missing: list[str] = field(default_factory=list)


def _free_to_delete(model: type[UsageRecord] | type[ModerationEvent]) -> ColumnElement[bool]:
    hold = retention_hold.holds.c
    day = func.timezone("UTC", model.occurred_at).cast(Date)
    return ~exists().where(
        hold.release_id.is_(None),
        hold.kind == "customer_org",
        hold.principal_id == model.customer_org_id,
        hold.since <= day,
        hold.until >= day,
    )


# 使用与日对账相同的入账日。冻结期间不能因归档而失去争议核对依据。
_NOT_IN_DISPUTE = text("""
    NOT EXISTS (SELECT 1 FROM closing_hold
    WHERE org=usage_record.customer_org_id
    AND day=(usage_record.created_at AT TIME ZONE 'Asia/Shanghai')::date)
""")


async def prune_usage_records(
    sessionmaker: async_sessionmaker[AsyncSession],
    ch: ClickHouse,
    *,
    days: int = USAGE_RECORD_DAYS,
    now: datetime | None = None,
    batch: int = 1000,
) -> UsagePruneReport:
    if days < MIN_USAGE_RECORD_DAYS:
        raise ValueError(f"usage_record 至少留 {MIN_USAGE_RECORD_DAYS} 天，配置为 {days}")
    now = now or datetime.now(UTC)
    report = UsagePruneReport(cutoff=now - timedelta(days=days))
    # 订阅仍有效的套餐用量还要参与额度桶计数，过期后再删
    plan_active = exists().where(
        EntitlementBucket.id == UsageRecord.plan_bucket_id,
        PlanSubscription.id == EntitlementBucket.subscription_id,
        PlanSubscription.expires_at > now,
    )
    after = 0
    while True:
        async with sessionmaker() as session:
            rows = (
                await session.execute(
                    select(
                        UsageRecord.id,
                        UsageRecord.customer_org_id,
                        UsageRecord.hold_id,
                        UsageRecord.settle_key,
                    )
                    .where(
                        UsageRecord.occurred_at < report.cutoff,
                        UsageRecord.id > after,
                        _free_to_delete(UsageRecord),
                        _NOT_IN_DISPUTE,
                        UsageRecord.plan_bucket_id.is_(None) | ~plan_active,
                    )
                    .order_by(UsageRecord.id)
                    .limit(batch)
                )
            ).all()
        if not rows:
            return report
        after = rows[-1].id
        archived = await _in_clickhouse(ch, sorted({r.hold_id for r in rows if r.hold_id}))
        ids = []
        for row in rows:
            if (
                row.hold_id
                and row.settle_key == hold_settle_key(row.hold_id)
                and (str(row.customer_org_id), row.hold_id) in archived
            ):
                ids.append(row.id)
            else:
                report.missing_count += 1
                if len(report.missing) < _MISSING_SAMPLE_SIZE:
                    report.missing.append(row.settle_key)
        if ids:
            report.deleted += await _delete_batch(sessionmaker, ids, report.cutoff)


async def _delete_batch(
    sessionmaker: async_sessionmaker[AsyncSession], ids: list[int], cutoff: datetime
) -> int:
    """删除一批明细，同一事务把其中的令牌消费累加到 pruned_spend_micros 并入审计。"""
    async with sessionmaker() as session, session.begin():
        await retention_hold.lock(session)
        await session.execute(text("SELECT pg_advisory_xact_lock_shared(7930,1)"))
        deleted = (
            await session.execute(
                delete(UsageRecord)
                .where(UsageRecord.id.in_(ids), _free_to_delete(UsageRecord), _NOT_IN_DISPUTE)
                .returning(
                    UsageRecord.token_id,
                    UsageRecord.bill_micros,
                    UsageRecord.point_quote,
                    UsageRecord.customer_org_id,
                    UsageRecord.settle_key,
                )
            )
        ).all()
        spent: dict[str, int] = defaultdict(int)
        archived = []
        for token_id, bill, quote, org, key in deleted:
            if quote and quote.get("wallet"):
                bill = quote["sale_micros"]
                archived.append({"org": org, "key": key})
            if bill > 0:
                spent[token_id] += bill
        if archived:
            # 原始用量已确认归档，保留对账凭证而不延长请求明细的保存期限。
            await session.execute(
                text("""
                INSERT INTO point_archived(org,key) VALUES(:org,:key) ON CONFLICT DO NOTHING
            """),
                archived,
            )
        if spent:
            await session.execute(
                _ADD_PRUNED_SPEND.bindparams(bindparam("token"), bindparam("spent")),
                [{"token": t, "spent": s} for t, s in spent.items()],
            )
        if deleted:
            await audit.append(
                session,
                SYSTEM_ACTOR,
                "usage_record.prune",
                "usage_record",
                f"{ids[0]}..{ids[-1]}",
                after={
                    "deleted": len(deleted),
                    "cutoff": cutoff.isoformat(),
                    "pruned_spend_micros": sum(spent.values()),
                },
            )
    return len(deleted)


@dataclass(slots=True)
class ModerationPruneReport:
    cutoff: datetime
    deleted: int = 0


async def prune_moderation_events(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    months: int = MODERATION_MONTHS,
    now: datetime | None = None,
    batch: int = 5000,
) -> ModerationPruneReport:
    now = now or datetime.now(UTC)
    if months < 1:
        raise ValueError("违规记录留存期限须为正")
    cutoff_day = retention_cutoff(now.astimezone(UTC).date(), months)
    report = ModerationPruneReport(cutoff=datetime.combine(cutoff_day, datetime.min.time(), UTC))
    while True:
        async with sessionmaker() as session, session.begin():
            await retention_hold.lock(session)
            chosen = (
                select(ModerationEvent.event_id)
                .where(
                    ModerationEvent.occurred_at < report.cutoff, _free_to_delete(ModerationEvent)
                )
                .order_by(ModerationEvent.occurred_at)
                .limit(batch)
                .scalar_subquery()
            )
            deleted = (
                await session.execute(
                    delete(ModerationEvent)
                    .where(ModerationEvent.event_id.in_(chosen))
                    .returning(ModerationEvent.event_id)
                )
            ).all()
            if not deleted:
                return report
            await audit.append(
                session,
                SYSTEM_ACTOR,
                "moderation_event.prune",
                "moderation_event",
                report.cutoff.date().isoformat(),
                after={"deleted": len(deleted), "retention_months": months},
            )
        report.deleted += len(deleted)
