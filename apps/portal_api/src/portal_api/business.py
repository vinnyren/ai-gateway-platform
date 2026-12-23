"""经营分析与财务入账分离。订阅按实际覆盖时长摊销，各项分配保留整数微元。"""

from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.plans import BILLING_TZ
from portal_api import audit


class ExpenseInput(BaseModel, extra="forbid"):
    period: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}$")
    revision: int = Field(ge=0)
    amount_micros: int = Field(ge=0, le=100000000000000, strict=True)
    basis: Literal["calls", "revenue"]
    note: str = Field(min_length=1, max_length=300, pattern=r"\S")


class Expense(BaseModel):
    period: str
    revision: int
    amount_micros: int
    basis: Literal["calls", "revenue"]
    note: str
    actor: str
    at: datetime


class Lifetime(BaseModel):
    customers: int
    total_micros: int
    average_micros: int | None
    first_at: datetime | None


class ChannelProfit(BaseModel):
    channel: str
    model: str
    mode: str
    calls: int
    unpriced: int
    billed: int
    missing: int
    known_cost: int
    nominal_points_micros: int
    amortized_micros: int
    share_micros: int
    revenue_micros: int
    margin: int | None
    allocated_micros: int = 0
    contribution_micros: int | None = None
    invoiced_calls: int = 0
    invoiced_micros: int = 0
    discrepancies: int = 0
    verified_margin: int | None = None


class BusinessSummary(BaseModel):
    period: str
    since: datetime
    until: datetime
    active: int
    previous: int
    retained: int
    channels: list[ChannelProfit]
    expenses: list[Expense]
    unused_plan_micros: int
    unallocated_micros: int
    lifetime: Lifetime
    point_debit_micros: int
    point_return_micros: int


async def register(session: AsyncSession, actor: audit.Actor, body: ExpenseInput) -> Expense:
    await session.execute(text("SELECT pg_advisory_xact_lock(7929,2)"))
    version = await session.scalar(
        text("""
        SELECT coalesce(max(revision),0) FROM operating_expense WHERE period=:period
    """),
        {"period": body.period},
    )
    if version != body.revision:
        raise HTTPException(409, "运营成本版本已变化，请刷新后核对")
    item = (
        (
            await session.execute(
                text("""
        INSERT INTO operating_expense(period,revision,amount_micros,basis,note,actor)
        VALUES(:period,:revision,:amount_micros,:basis,:note,:actor) RETURNING *
    """),
                {**body.model_dump(), "actor": actor.subject, "revision": version + 1},
            )
        )
        .mappings()
        .one()
    )
    result = Expense.model_validate(item)
    await audit.append(
        session,
        actor,
        "operating_expense.set",
        "operating_expense",
        body.period,
        after=result.model_dump(mode="json"),
        note=body.note,
    )
    await session.commit()
    return result


def allocate(rows: list[ChannelProfit], expense: Expense | None) -> int:
    """对累计权重取整后作差，最后一行承接舍入尾差。无基数的金额单列。"""
    total = expense.amount_micros if expense else 0
    weights = [
        r.revenue_micros if expense and expense.basis == "revenue" else r.calls for r in rows
    ]
    base = sum(weights)
    used = weight = 0
    for row, w in zip(rows, weights, strict=True):
        weight += w
        target = total * weight // base if base else 0
        row.allocated_micros = target - used
        used = target
        if row.margin is not None:
            row.contribution_micros = row.margin - row.share_micros - row.allocated_micros
            if expense and row.invoiced_calls == row.calls and not row.discrepancies:
                row.verified_margin = (
                    row.revenue_micros
                    - row.invoiced_micros
                    - row.share_micros
                    - row.allocated_micros
                )
    return total - used


# 同一订阅的有偿使用按覆盖调用次数平摊，避免每个渠道重复确认购买款。
# 合作分成沿用合作报表的同一应用、同一账期先合计再取整。
_PROFIT = text("""
    WITH usage AS (
        SELECT u.id,u.channel_id AS channel,u.model,u.cost_micros,u.bill_micros,u.unpriced,
            p.amount AS invoice_cost,
            CASE WHEN u.plan_bucket_id IS NOT NULL THEN '套餐'
                 WHEN u.point_quote->>'wallet'='true' THEN '点点' ELSE '按量' END AS mode,
            CASE WHEN u.point_quote->>'wallet'='true'
                 THEN coalesce((u.point_quote->>'micros')::bigint,0) ELSE 0 END AS nominal,
            CASE WHEN u.succeeded AND u.plan_units>0 THEN b.subscription_id END AS sub,
            a.id AS partner, a.bps
        FROM usage_record u
        LEFT JOIN LATERAL (
            SELECT amount FROM supplier_charge WHERE reference=u.settle_key
            AND channel=u.channel_id ORDER BY revision DESC LIMIT 1
        ) p ON true
        LEFT JOIN entitlement_bucket b ON b.id=u.plan_bucket_id
             AND b.customer_org_id=u.customer_org_id
        LEFT JOIN LATERAL (
            SELECT id,bps FROM partner_app
            WHERE org=u.customer_org_id AND token::text=u.token_id AND NOT u.unpriced
                AND u.occurred_at>=start_at AND (end_at IS NULL OR u.occurred_at<end_at)
            ORDER BY start_at DESC LIMIT 1
        ) a ON true
        WHERE u.occurred_at>=:since AND u.occurred_at<:until
    ), earned AS (
        SELECT id, floor(price_micros*extract(epoch FROM least(expires_at,:until)-starts_at)
                /extract(epoch FROM expires_at-starts_at)) -
             floor(price_micros*extract(epoch FROM greatest(starts_at,:since)-starts_at)
                /extract(epoch FROM expires_at-starts_at)) AS portion
        FROM plan_subscription WHERE starts_at<:until AND expires_at>:since
            AND ledger_txn_id IS NOT NULL
    ), amounts AS (
        SELECT u.*,
            count(*) OVER (PARTITION BY sub) AS uses,
            row_number() OVER (PARTITION BY sub ORDER BY u.id) AS seq,
            coalesce(e.portion,0) AS portion,
            sum(u.bill_micros) OVER (PARTITION BY partner ORDER BY u.id) AS cumulative
        FROM usage u LEFT JOIN earned e ON e.id=u.sub
    ), grouped AS (
        SELECT channel,model,mode,count(*) calls,count(*) FILTER(WHERE unpriced) unpriced,
            count(invoice_cost) invoiced_calls,coalesce(sum(invoice_cost),0) invoiced_micros,
            count(*) FILTER(WHERE invoice_cost IS NOT NULL
              AND invoice_cost IS DISTINCT FROM cost_micros) discrepancies,
            sum(bill_micros) billed,count(*) FILTER(WHERE cost_micros IS NULL) missing,
            coalesce(sum(cost_micros),0) known_cost,sum(nominal) nominal_points_micros,
            sum(floor(portion*seq/uses)-floor(portion*(seq-1)/uses)) amortized_micros,
            coalesce(sum(floor(cumulative*bps/10000)
                -floor((cumulative-bill_micros)*bps/10000)),0) share_micros
        FROM amounts GROUP BY 1,2,3
    )
    SELECT *,billed+amortized_micros AS revenue_micros,
        CASE WHEN missing=0 AND unpriced=0 THEN billed+amortized_micros-known_cost END margin,
        (SELECT coalesce(sum(portion),0) FROM earned) total_plan
    FROM grouped
    UNION ALL
    SELECT NULL,NULL,NULL,0,0,0,0,0,0,0,0,0,0,0,0,NULL,coalesce(sum(portion),0) FROM earned
    ORDER BY billed DESC,channel,model,mode
""")


async def summary(
    session: AsyncSession, since: datetime, until: datetime, prior: datetime
) -> BusinessSummary:
    period = since.astimezone(BILLING_TZ).strftime("%Y-%m")
    args = {"since": since, "until": until, "prior": prior, "period": period}
    active, cohort, retained = (
        await session.execute(
            text("""
        WITH customers AS (
            SELECT customer_org_id, bool_or(occurred_at>=:since) active,
                   bool_or(occurred_at<:since) past
            FROM usage_record WHERE occurred_at>=:prior AND occurred_at<:until
            GROUP BY customer_org_id
        )
        SELECT count(*) FILTER(WHERE active),count(*) FILTER(WHERE past),
               count(*) FILTER(WHERE active AND past) FROM customers
    """),
            args,
        )
    ).one()
    lifetime = Lifetime.model_validate(
        (
            await session.execute(
                text("""
        WITH accounts AS (
            SELECT t.customer_org_id,-sum(e.amount_micros) value,min(t.created_at) first_at
            FROM ledger_txn t JOIN ledger_entry e ON t.id=e.txn_id
            JOIN ledger_account a ON e.account_id=a.id
            WHERE t.created_at<:until AND a.code='revenue'
              AND t.kind IN ('consumption','plan_purchase') AND t.customer_org_id IS NOT NULL
            GROUP BY t.customer_org_id HAVING sum(e.amount_micros)<0
        )
        SELECT count(*) customers,coalesce(sum(value),0) total_micros,
            floor(avg(value)) average_micros,min(first_at) first_at FROM accounts
    """),
                args,
            )
        )
        .mappings()
        .one()
    )
    point_debit, point_return = (
        await session.execute(
            text("""
        SELECT coalesce(sum(greatest(f.micros,0)),0),coalesce(sum(greatest(-f.micros,0)),0)
          FROM point_payment p JOIN point_funds f USING(org,key)
          JOIN ledger_txn t ON t.id=p.ledger_txn_id AND t.customer_org_id=p.org
          WHERE t.created_at>=:since AND t.created_at<:until
    """),
            args,
        )
    ).one()
    expenses = [
        Expense.model_validate(e)
        for e in (
            await session.execute(
                text("""
        SELECT * FROM operating_expense WHERE period=:period ORDER BY revision DESC LIMIT 10
    """),
                args,
            )
        ).mappings()
    ]
    rows = []
    total_plan = 0
    for r in (await session.execute(_PROFIT, args)).mappings():
        if r["channel"] is None:
            total_plan = int(r["total_plan"])
        else:
            rows.append(ChannelProfit.model_validate(r))
    unallocated = allocate(rows, expenses[0] if expenses else None)
    return BusinessSummary(
        period=period,
        since=since,
        until=until,
        active=active,
        previous=cohort,
        retained=retained,
        channels=rows,
        expenses=expenses,
        lifetime=lifetime,
        point_debit_micros=int(point_debit),
        point_return_micros=int(point_return),
        unused_plan_micros=total_plan - sum(row.amortized_micros for row in rows),
        unallocated_micros=unallocated,
    )
