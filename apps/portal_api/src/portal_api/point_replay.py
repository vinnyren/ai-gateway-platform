"""按指定价目回放最近 30 天的已结算现金调用。只读，不写钱包。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.points import PointPolicy
from gw_domain.price_book import PriceBook
from gw_domain.pricing import Usage
from portal_api.models import LedgerEntry, LedgerTxn, PriceBookVersion, UsageRecord

SAMPLE_LIMIT = 5000


class Replay(BaseModel):
    version: int
    policy: PointPolicy
    start: datetime
    end: datetime
    limited: bool
    examined: int
    matched: int
    excluded_plan: int
    missing_price: int
    ledger_mismatch: int
    original_micros: int
    replay_micros: int
    charged: str
    residue: str


async def replay(session: AsyncSession, row: PriceBookVersion) -> Replay:
    end = datetime.now(UTC)
    start = end - timedelta(days=30)
    book = PriceBook.parse(row.content)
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
    records = (
        await session.execute(
            select(UsageRecord, debit)
            .where(UsageRecord.occurred_at >= start, UsageRecord.occurred_at < end)
            .order_by(UsageRecord.occurred_at.desc(), UsageRecord.id.desc())
            .limit(SAMPLE_LIMIT + 1)
        )
    ).all()
    matched = plan = missing = mismatch = original = forecast = 0
    amount = residue = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 64
        for item, actual in records[:SAMPLE_LIMIT]:
            if item.bill_micros != (actual or 0):
                mismatch += 1
            if item.plan_bucket_id is not None:
                plan += 1
                continue
            rule = book.sell_rule(item.model, item.price_tier, str(item.customer_org_id))
            if item.unpriced or rule is None:
                missing += 1
                continue
            usage = Usage(**item.usage)
            quote = book.points.convert(
                book.billing.amount(rule, usage, item.succeeded),
                model=item.model,
                channel=item.channel_id,
                group=item.price_tier,
                at=item.budget_at or item.occurred_at,
                tokens=usage.total_tokens,
            )
            matched += 1
            original += item.bill_micros
            forecast += quote.micros
            amount += Decimal(quote.charged)
            residue += Decimal(quote.residue)

    return Replay(
        version=row.version,
        policy=book.points,
        start=start,
        end=end,
        limited=len(records) > SAMPLE_LIMIT,
        examined=min(len(records), SAMPLE_LIMIT),
        matched=matched,
        excluded_plan=plan,
        missing_price=missing,
        ledger_mismatch=mismatch,
        original_micros=original,
        replay_micros=forecast,
        charged=format(amount, ".2f"),
        residue=format(residue, "f"),
    )
