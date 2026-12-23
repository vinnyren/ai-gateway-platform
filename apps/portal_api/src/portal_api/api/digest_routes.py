"""客户组织的账单订阅、预算耗尽估计和七日有效的后台月账单导出。"""

import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.plans import BILLING_TZ
from portal_api import audit, billing_delivery
from portal_api.api.credit_routes import XLSX, statement_file
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require_org
from portal_api.models import CustomerNotification, MonthlyStatement

router = APIRouter(prefix="/customer-orgs/{org_id}/billing-digest")
logger = logging.getLogger(__name__)


class DigestPreference(BaseModel):
    frequency: Literal["none", "daily", "weekly", "monthly"]
    by_email: bool = False
    by_webhook: bool = False
    thresholds: list[int] = Field(default=[70, 85, 95], max_length=5)

    @field_validator("thresholds")
    @classmethod
    def valid_thresholds(cls, values: list[int]) -> list[int]:
        if any(x < 1 or x > 100 for x in values) or values != sorted(set(values)):
            raise ValueError("预算提醒比例需在 1 至 100 之间，按从小到大排列且不可重复")
        return values


class BillingDelivery(BaseModel):
    title: str
    at: datetime
    email: str | None
    webhook: str | None
    period: str | None
    email_attempts: int | None
    email_retry: datetime | None
    webhook_attempts: int
    http_status: int | None


class UsageEstimate(BaseModel):
    days: int
    actual_micros: int
    daily_micros: int
    projected_end: datetime | None


class BillJob(BaseModel):
    revision: int | None = None
    id: uuid.UUID
    period: str
    statement_id: uuid.UUID
    created_at: datetime
    ready_at: datetime | None
    expires_at: datetime | None
    failed: bool


class DigestBoard(DigestPreference):
    last_delivery: datetime | None
    cap_micros: int | None
    used_micros: int
    reset_at: datetime | None
    estimates: list[UsageEstimate]
    jobs: list[BillJob]
    deliveries: list[BillingDelivery]


def _start(today: date, frequency: str) -> date:
    if frequency == "monthly":
        return today.replace(day=1)
    if frequency == "weekly":
        return today - timedelta(days=today.weekday())
    return today


async def _usage(session: AsyncSession, org: uuid.UUID, start: datetime, stop: datetime) -> int:
    return int(
        await session.scalar(
            text("""
        SELECT coalesce(sum(CASE WHEN point_quote->>'wallet'='true'
                THEN (point_quote->>'sale_micros')::bigint ELSE bill_micros END),0)
        FROM usage_record WHERE customer_org_id=:org
        AND coalesce(budget_at,occurred_at)>=:start AND coalesce(budget_at,occurred_at)<:stop
    """),
            {"org": org, "start": start, "stop": stop},
        )
    )


async def outlook(
    session: AsyncSession, org: uuid.UUID, now: datetime
) -> tuple[int | None, int, datetime | None, list[UsageEstimate]]:
    budget = (
        await session.execute(
            text("""
       SELECT cap_micros,period,reset_at FROM customer_budget_version
       WHERE customer_org_id=:org AND subject_id=:org AND tag IS NULL AND effective_at<=:at
       ORDER BY version DESC LIMIT 1
    """),
            {"org": org, "at": now},
        )
    ).first()
    midnight = datetime.combine(now.astimezone(BILLING_TZ).date(), time(), BILLING_TZ)
    reset = None
    used = 0
    cap = budget.cap_micros if budget else None
    if budget and cap:
        period = midnight.replace(day=1) if budget.period == "monthly" else midnight
        used = await _usage(session, org, max(period, budget.reset_at or period), now)
        reset = (
            (period + timedelta(days=32)).replace(day=1)
            if budget.period == "monthly"
            else period + timedelta(days=1)
        )
    estimates = []
    for n in (7, 30):
        actual = await _usage(session, org, midnight - timedelta(days=n), midnight)
        projected = None
        if cap and reset:
            if cap <= used:
                projected = now
            elif actual:
                seconds = (cap - used) * n * 86400 // actual
                if seconds < (reset - now).total_seconds():
                    projected = now + timedelta(seconds=seconds)
        estimates.append(
            UsageEstimate(
                days=n,
                actual_micros=actual,
                daily_micros=(actual + n // 2) // n,
                projected_end=projected,
            )
        )
    return cap, used, reset, estimates


@router.get("")
async def read_digest(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> DigestBoard:
    await require_org(request, session, principal, org_id, "statement", "read")
    args = {"org": org_id}
    pref = (
        await session.execute(text("SELECT * FROM billing_digest WHERE org=:org"), args)
    ).first()
    cap, used, reset, estimates = await outlook(session, org_id, datetime.now(UTC))
    rows = await session.execute(
        text("""
        SELECT j.id,j.revision,m.id statement_id,m.period,
            j.created_at,j.ready_at,j.expires_at,j.failed
        FROM billing_export j
        JOIN monthly_statement m ON (j.statement_id,j.org)=(m.id,m.customer_org_id)
        WHERE j.org=:org AND (j.expires_at IS NULL OR j.expires_at>now())
        ORDER BY j.created_at DESC LIMIT 30
    """),
        args,
    )
    recent = await session.execute(
        text("""
        SELECT n.title,d.created_at AS at,d.status AS webhook,e.status AS email,
               CASE WHEN d.kind='billing_digest' THEN d.period END AS period,
               e.attempts AS email_attempts,d.attempts AS webhook_attempts,d.http_status,
               CASE WHEN e.status='pending' THEN e.next_attempt_at END AS email_retry
        FROM billing_delivery d JOIN customer_notification n ON n.id=d.id
        LEFT JOIN email_message e ON e.notification_id=d.id AND e.customer_org_id=d.org
        WHERE d.org=:org ORDER BY d.created_at DESC LIMIT 20
    """),
        args,
    )
    return DigestBoard(
        deliveries=[BillingDelivery.model_validate(row) for row in recent.mappings()],
        by_email=pref.by_email if pref else False,
        by_webhook=pref.by_webhook if pref else False,
        thresholds=pref.thresholds if pref else [70, 85, 95],
        frequency=pref.frequency if pref else "none",
        last_delivery=pref.last_delivery if pref else None,
        cap_micros=cap,
        used_micros=used,
        reset_at=reset,
        estimates=estimates,
        jobs=[BillJob.model_validate(r) for r in rows.mappings()],
    )


@router.put("")
async def set_digest(
    org_id: uuid.UUID,
    body: DigestPreference,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> DigestPreference:
    await require_org(request, session, principal, org_id, "payment", "create_own")
    await session.execute(
        text("""
        INSERT INTO billing_digest(org,frequency,by_email,by_webhook,thresholds)
        VALUES(:org,:frequency,:by_email,:by_webhook,:thresholds)
        ON CONFLICT(org) DO UPDATE SET frequency=excluded.frequency,
          by_email=excluded.by_email,by_webhook=excluded.by_webhook,
          thresholds=excluded.thresholds,
          changed_at=CASE WHEN billing_digest.frequency<>excluded.frequency THEN now()
                          ELSE billing_digest.changed_at END,
          last_period=CASE WHEN billing_digest.frequency=excluded.frequency
                           THEN billing_digest.last_period END
    """),
        {"org": org_id, **body.model_dump()},
    )
    await audit.append(
        session,
        actor,
        "billing_digest.change",
        "customer_org",
        str(org_id),
        after=body.model_dump(),
    )
    await session.commit()
    return body


async def deliver(factory: async_sessionmaker[AsyncSession], now: datetime) -> None:
    """维护任务补偿中断的导出；按北京时间推送最近已结束周期。"""
    async with factory.begin() as session:
        await session.execute(
            text("""
            DELETE FROM billing_export WHERE expires_at<=:now
            OR (failed AND created_at<=:now-interval '7 days')
        """),
            {"now": now},
        )
        jobs = list(
            await session.scalars(
                text("""
            SELECT id FROM billing_export WHERE ready_at IS NULL AND NOT failed
            ORDER BY created_at LIMIT 100
        """)
            )
        )
        await session.execute(
            text("""
            INSERT INTO billing_digest(org,frequency)
            SELECT DISTINCT customer_org_id,'none' FROM customer_budget_version
            WHERE customer_org_id=subject_id AND cap_micros>0 AND tag IS NULL
            ON CONFLICT DO NOTHING
        """)
        )
        orgs = list(
            await session.scalars(
                text("""
            SELECT d.org FROM billing_digest d JOIN customer_org o ON o.id=d.org
            WHERE (frequency<>'none' OR cardinality(thresholds)>0) AND o.status='active'
        """)
            )
        )
    for job in jobs:
        await prepare(factory, job)
    today = now.astimezone(BILLING_TZ).date()
    for org in orgs:
        async with factory.begin() as session:
            pref = (
                await session.execute(
                    text("""
                SELECT * FROM billing_digest WHERE org=:org
                FOR UPDATE SKIP LOCKED
            """),
                    {"org": org},
                )
            ).first()
            if not pref:
                continue
            if pref.thresholds:
                cap, used, reset, _ = await outlook(session, org, now)
                if cap and reset:
                    for threshold in pref.thresholds:
                        if used * 100 >= cap * threshold:
                            await billing_delivery.enqueue(
                                session,
                                org,
                                now,
                                "budget_threshold",
                                f"{reset.isoformat()}/{threshold}",
                                used,
                                cap,
                                threshold,
                                pref.by_email,
                                pref.by_webhook,
                            )
            if pref.frequency == "none":
                continue
            end = _start(today, pref.frequency)
            start = _start(end - timedelta(days=1), pref.frequency)
            if pref.changed_at.astimezone(BILLING_TZ).date() >= end or pref.last_period == start:
                continue
            total = await _usage(
                session,
                org,
                datetime.combine(start, time(), BILLING_TZ),
                datetime.combine(end, time(), BILLING_TZ),
            )
            await billing_delivery.enqueue(
                session,
                org,
                now,
                "billing_digest",
                f"{start} 至 {end - timedelta(days=1)}",
                total,
                None,
                None,
                pref.by_email,
                pref.by_webhook,
                await session.scalar(
                    text(
                        "SELECT id FROM monthly_statement WHERE customer_org_id=:org "
                        "AND period=:period"
                    ),
                    {"org": org, "period": start.strftime("%Y-%m")},
                )
                if pref.frequency == "monthly"
                else None,
            )
            await session.execute(
                text("""
                UPDATE billing_digest SET last_period=:p,last_delivery=:now WHERE org=:org
            """),
                {"org": org, "p": start, "now": now},
            )


class ExportOrder(BaseModel):
    statement_id: uuid.UUID
    request_id: uuid.UUID


async def prepare(factory: async_sessionmaker[AsyncSession], job: uuid.UUID) -> None:
    try:
        async with factory.begin() as session:
            row = (
                await session.execute(
                    text("""
                SELECT * FROM billing_export WHERE id=:id AND NOT failed AND ready_at IS NULL
                FOR UPDATE SKIP LOCKED
            """),
                    {"id": job},
                )
            ).first()
            if not row:
                return
            statement = await session.get(
                MonthlyStatement, row.statement_id, with_for_update={"read": True}
            )
            if not statement or statement.customer_org_id != row.org:
                raise ValueError("导出对象不匹配")
            version = await session.scalar(
                text("""
                SELECT coalesce(max(revision),1) FROM statement_revision WHERE statement_id=:id
            """),
                {"id": statement.id},
            )
            excel = await statement_file(session, statement)
            await session.execute(
                text("""
                UPDATE billing_export SET data=:data,ready_at=now(),revision=:version,
                    expires_at=now()+interval '7 days' WHERE id=:id
            """),
                {"data": bytes(excel.body), "id": job, "version": version},
            )
            session.add(
                CustomerNotification(
                    customer_org_id=row.org,
                    kind="export_ready",
                    title="账单导出完成",
                    body=(
                        f"{statement.period} 月结账单 {statement.id} 已生成，"
                        "请在七天内前往充值与账单下载。"
                    ),
                )
            )
    except Exception:
        logger.exception("failed preparing billing export %s", job)
        async with factory.begin() as session:
            await session.execute(
                text("""
                UPDATE billing_export SET failed=true WHERE id=:id AND ready_at IS NULL
            """),
                {"id": job},
            )


@router.post("/exports", status_code=202)
async def queue_export(
    org_id: uuid.UUID,
    body: ExportOrder,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    background_tasks: BackgroundTasks,
) -> uuid.UUID:
    await require_org(request, session, principal, org_id, "statement", "read")
    args = {"id": body.request_id, "bill": body.statement_id, "org": org_id}
    if not await session.scalar(
        text("""
        SELECT 1 FROM monthly_statement WHERE id=:bill AND customer_org_id=:org FOR UPDATE
    """),
        args,
    ):
        raise HTTPException(404, "本组织无此账单")
    created = await session.scalar(
        text("""
        INSERT INTO billing_export(id,org,statement_id) VALUES(:id,:org,:bill)
        ON CONFLICT DO NOTHING RETURNING id
    """),
        args,
    )
    if not created and not await session.scalar(
        text("""
        SELECT 1 FROM billing_export WHERE id=:id AND org=:org AND statement_id=:bill
    """),
        args,
    ):
        raise HTTPException(409, "导出请求号重复")
    if created:
        await audit.append(
            session,
            actor,
            "statement.export",
            "monthly_statement",
            str(body.statement_id),
            after={"job": str(body.request_id)},
        )
    await session.commit()
    background_tasks.add_task(prepare, request.app.state.sessionmaker, body.request_id)
    return body.request_id


@router.get("/exports/{job_id}")
async def download_export(
    org_id: uuid.UUID,
    job_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> Response:
    await require_org(request, session, principal, org_id, "statement", "read")
    data = await session.scalar(
        text("""
        SELECT data FROM billing_export WHERE org=:org AND id=:id AND expires_at>now()
    """),
        {"org": org_id, "id": job_id},
    )
    if not data:
        raise HTTPException(404, "未找到已就绪且在七日有效期内的账单")
    return Response(
        bytes(data),
        media_type=XLSX,
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="billing-{job_id}.xlsx"',
        },
    )
