"""按指定价目回放最近 30 天的已结算现金和点点调用。只读，不写钱包。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import column, func, select, table, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.bundles import prorated_sale
from gw_domain.plans import BILLING_TZ
from gw_domain.points import PointPolicy
from gw_domain.price_book import PriceBook
from gw_domain.pricing import Usage
from portal_api.models import LedgerEntry, LedgerTxn, PriceBookVersion, UsageRecord

SAMPLE_LIMIT = 5000


class HourlyQuote(BaseModel):
    hour: int
    points: str
    charged: str
    reserve: str
    matched_rules: tuple[int, ...]


class TimeComparison(BaseModel):
    model: str
    channel: str
    tokens: int
    sale_micros: int
    hours: list[HourlyQuote]


def compare_hours(
    policy: PointPolicy, sale: int, model: str, channel: str, group: str, tokens: int, at: datetime
) -> TimeComparison:
    """Keep the same metered sample and compare all Beijing hour boundaries."""
    quotes = []
    for hour in range(24):
        stamp = at.astimezone(BILLING_TZ).replace(hour=hour, minute=0, second=0, microsecond=0)
        quote = policy.convert(
            sale, model=model, channel=channel, group=group, at=stamp, tokens=tokens
        )
        reserve = policy.reserve_units(sale, model, group, stamp)
        quotes.append(
            HourlyQuote(
                hour=hour,
                points=quote.exact,
                charged=quote.charged,
                reserve=format(Decimal(reserve) / 100, ".2f"),
                matched_rules=quote.matched_rules,
            )
        )
    return TimeComparison(
        model=model, channel=channel, tokens=tokens, sale_micros=sale, hours=quotes
    )


class Replay(BaseModel):
    comparison: TimeComparison | None = None
    version: int
    policy: PointPolicy
    start: datetime
    end: datetime
    limited: bool
    examined: int
    sampled_windows: int
    oldest_sample: datetime | None
    newest_sample: datetime | None
    matched: int
    excluded_plan: int
    missing_price: int
    ledger_mismatch: int
    original_micros: int
    replay_micros: int
    projected_micros: int
    affected_customers: int
    affected_calls: int
    sampled_customers: int
    charged: str
    residue: str


async def replay(
    session: AsyncSession,
    row: PriceBookVersion,
    *,
    draft: PriceBook | None = None,
    orgs: tuple[UUID, ...] = (),
) -> Replay:
    end = datetime.now(UTC)
    start = end - timedelta(days=30)
    book = draft or PriceBook.parse(row.content)
    debit = (
        select(func.sum(LedgerEntry.amount_micros))
        .join(LedgerTxn, LedgerTxn.id == LedgerEntry.txn_id)
        .where(
            LedgerEntry.txn_id == UsageRecord.ledger_txn_id,
            LedgerTxn.customer_org_id == UsageRecord.customer_org_id,
            LedgerTxn.idempotency_key == UsageRecord.settle_key,
            LedgerEntry.amount_micros > 0,
        )
        .correlate(UsageRecord)
        .scalar_subquery()
    )
    bundles = table("bundle_settlement", column("settle_key"), column("stages", JSONB))
    records = (
        await session.execute(
            select(UsageRecord, debit, bundles.c.stages)
            .outerjoin(bundles, bundles.c.settle_key == UsageRecord.settle_key)
            .where(UsageRecord.occurred_at >= start, UsageRecord.occurred_at < end)
            .where(UsageRecord.customer_org_id.in_(orgs) if orgs else true())
            .order_by(UsageRecord.occurred_at.desc(), UsageRecord.id.desc())
            .limit(SAMPLE_LIMIT + 1)
        )
    ).all()
    matched = plan = missing = mismatch = original = forecast = 0
    projected = affected_calls = 0
    affected: set[UUID] = set()
    sampled: set[UUID] = set()
    comparison: TimeComparison | None = None
    amount = residue = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 64
        for item, actual, stages in records[:SAMPLE_LIMIT]:
            if item.bill_micros != (actual or 0):
                mismatch += 1
            if item.plan_bucket_id is not None:
                plan += 1
                continue
            rule = book.sell_rule(item.model, item.price_tier, str(item.customer_org_id))
            if item.unpriced or rule is None or (stages is not None and not rule.per_request):
                missing += 1
                continue
            usage = Usage(**item.usage)
            if stages is not None:
                # 归档末行是别名的整合成本，不是参与计价的成员。
                members = stages[:-1]
                sell = prorated_sale(
                    rule.per_request,
                    sum(stage["produced"] for stage in members),
                    len(members),
                    item.succeeded,
                )
            else:
                sell = book.billing.amount(rule, usage, item.succeeded)
            quote = book.points.convert(
                sell,
                model=item.model,
                channel=item.channel_id,
                group=item.price_tier,
                at=item.budget_at or item.occurred_at,
                tokens=usage.total_tokens,
            )
            if sell > 0 and (comparison is None or sell > comparison.sale_micros):
                # Delay the 24 conversions until after the scan.
                comparison = TimeComparison(
                    model=item.model,
                    channel=item.channel_id,
                    tokens=usage.total_tokens,
                    sale_micros=sell,
                    hours=[],
                )
                selected_group = item.price_tier
                selected_time = item.budget_at or item.occurred_at
            matched += 1
            snapshot = item.point_quote or {}
            # 现金调用仍按现金计价，只有实际扣点的记录才纳入折算和舍入差额。
            paid_points = snapshot.get("wallet")
            before = int(snapshot["micros"]) if paid_points else item.bill_micros
            after = quote.micros if paid_points else sell
            original += before
            projected += after
            sampled.add(item.customer_org_id)
            if before != after:
                affected.add(item.customer_org_id)
                affected_calls += 1
            forecast += quote.micros
            amount += Decimal(quote.charged)
            residue += Decimal(quote.residue)

    if comparison:
        comparison = compare_hours(
            book.points,
            comparison.sale_micros,
            comparison.model,
            comparison.channel,
            selected_group,
            comparison.tokens,
            selected_time,
        )
    # 与查询使用相同的半开区间。按北京时间日期去重可能把一次跨午夜调用算作两天。
    sample = records[:SAMPLE_LIMIT]
    windows = {(item.occurred_at - start) // timedelta(days=1) for item, _, _ in sample}
    return Replay(
        comparison=comparison,
        version=row.version,
        policy=book.points,
        start=start,
        end=end,
        limited=len(records) > SAMPLE_LIMIT,
        examined=len(sample),
        sampled_windows=len(windows),
        oldest_sample=sample[-1][0].occurred_at if sample else None,
        newest_sample=sample[0][0].occurred_at if sample else None,
        matched=matched,
        excluded_plan=plan,
        missing_price=missing,
        ledger_mismatch=mismatch,
        original_micros=original,
        replay_micros=forecast,
        projected_micros=projected,
        affected_customers=len(affected),
        affected_calls=affected_calls,
        sampled_customers=len(sampled),
        charged=format(amount, ".2f"),
        residue=format(residue, "f"),
    )
