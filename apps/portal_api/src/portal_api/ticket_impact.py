"""按工单关联失败调用计算故障赔付。只使用本组织同模型、同渠道的结算样本。"""

import math
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class SLATariff(BaseModel, extra="forbid"):
    per_minute: int = Field(strict=True, ge=0, le=10**10, multiple_of=10000)
    per_failure: int = Field(strict=True, ge=0, le=10**10, multiple_of=10000)
    ceiling: int = Field(strict=True, gt=0, le=10**10, multiple_of=10000)


class FailureWindow(BaseModel):
    first_failure: datetime
    last_failure: datetime
    recovered_at: datetime | None
    minutes: int
    failures: int
    keys: int


class TicketImpact(BaseModel):
    model: str | None = None
    window: FailureWindow | None = None
    orders: list[int] = Field(default_factory=list)
    unavailable: str | None = None


class SLAAssessment(BaseModel):
    model: str
    window: FailureWindow
    tariff: SLATariff
    amount: int


async def measure(session: AsyncSession, org: UUID, ticket: UUID) -> tuple[TicketImpact, str]:
    args = {"ticket": ticket, "org": org}
    row = (
        await session.execute(
            text("""
        SELECT t.call_id,u.model,u.channel_id,u.occurred_at,u.succeeded
        FROM support_ticket t LEFT JOIN usage_record u
          ON u.customer_org_id=t.org AND u.call_id=t.call_id
        WHERE t.id=:ticket AND t.org=:org ORDER BY u.id LIMIT 1
    """),
            args,
        )
    ).first()
    if not row:
        raise HTTPException(404, "工单不存在")
    if not row.call_id or not row.occurred_at:
        return TicketImpact(unavailable="请在开单时关联本组织可查的失败调用号"), ""
    params = {**args, "at": row.occurred_at, "model": row.model, "channel": row.channel_id}
    orders = list(
        await session.scalars(
            text("""
        SELECT o.id FROM supply_order o JOIN channel c ON c.id=o.channel_id
        WHERE c.name=:channel AND o.category='验真复核'
        AND o.opened_at BETWEEN CAST(:at AS timestamptz)-interval '24 hours'
            AND CAST(:at AS timestamptz)+interval '24 hours'
        ORDER BY o.id DESC LIMIT 10
    """),
            params,
        )
    )
    result = TicketImpact(model=row.model, orders=orders)
    if row.succeeded:
        result.unavailable = "关联调用成功，无法按故障测算。可核对验真记录后回复客户。"
        return result, row.channel_id
    evidence = (
        await session.execute(
            text("""
        WITH adjacent AS (
            SELECT occurred_at,call_id,token_id,succeeded FROM usage_record
            WHERE customer_org_id=:org AND model=:model AND channel_id=:channel
              AND occurred_at BETWEEN CAST(:at AS timestamptz)-interval '30 minutes'
                  AND CAST(:at AS timestamptz)+interval '30 minutes'
        ), bounds AS (
            SELECT max(occurred_at) FILTER (WHERE occurred_at<:at) previous,
                   min(occurred_at) FILTER (WHERE occurred_at>:at) recovered
            FROM adjacent WHERE succeeded
        )
        SELECT min(occurred_at) AS first_failure,max(occurred_at) AS last_failure,
           max(recovered) AS recovered_at,count(DISTINCT call_id) AS failures,
           count(DISTINCT token_id) AS keys
        FROM adjacent CROSS JOIN bounds WHERE NOT succeeded
          AND (previous IS NULL OR occurred_at>previous)
          AND (recovered IS NULL OR occurred_at<recovered)
    """),
            params,
        )
    ).one()
    if not evidence.failures:
        raise HTTPException(409, "缺少失败样本，请刷新工单")
    elapsed = (evidence.recovered_at or evidence.last_failure) - evidence.first_failure
    result.window = FailureWindow(
        **evidence._mapping, minutes=max(1, math.ceil(elapsed.total_seconds() / 60))
    )
    if await session.scalar(
        text("""
        SELECT 1 FROM ticket_assessment t JOIN approval a ON a.id=t.approval_id
        WHERE t.org=:org AND t.model=:model AND t.channel_name=:channel
          AND a.status IN ('pending','approved','applied')
          AND t.first_failure<=:last AND t.last_failure>=:first LIMIT 1
    """),
        {**params, "first": evidence.first_failure, "last": evidence.last_failure},
    ):
        result.unavailable = "该故障时段已有有效赔付申请，请先核查审批记录。"
    return result, row.channel_id


async def assess(
    session: AsyncSession, org: UUID, ticket: UUID, tariff: SLATariff, expected: int
) -> tuple[SLAAssessment, str]:
    # 不同工单也可能引用同一故障片段。按组织串行复核并持锁到审批及快照写入。
    await session.execute(
        text("SELECT id FROM customer_org WHERE id=:org FOR UPDATE"), {"org": org}
    )
    report, channel = await measure(session, org, ticket)
    if report.unavailable or not report.window or not report.model:
        raise HTTPException(409, report.unavailable or "请先核查故障")
    window = report.window
    amount = min(
        tariff.ceiling, window.minutes * tariff.per_minute + window.failures * tariff.per_failure
    )
    if expected != amount:
        raise HTTPException(409, "测算金额已变化，请重新核查调用后提交")
    return SLAAssessment(model=report.model, window=window, tariff=tariff, amount=amount), channel
