"""客户通知：站内信（组织成员查看、标记已读）、提醒设置（组织管理员）与通知邮件发送记录（运营排查）。"""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from portal_api import alerts, audit, customer, notifications
from portal_api.api import risk_routes
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.authz import member_of
from portal_api.models import ApiToken, CustomerNotification, CustomerOrg, EmailMessage
from portal_api.settings import Settings

router = APIRouter(prefix="/api/v1", tags=["notifications"])
router.include_router(risk_routes.router)


class NotificationOut(BaseModel):
    id: uuid.UUID
    kind: str
    title: str
    body: str
    created_at: datetime
    unread: bool


class NotificationsOut(BaseModel):
    items: list[NotificationOut]
    # 当前成员的未读条数；员工查看时为 0
    unread: int


class EmailMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_org_id: uuid.UUID
    notification_id: uuid.UUID
    kind: str
    recipients_masked: list[str]
    status: str
    attempts: int
    error: str | None
    created_at: datetime
    sent_at: datetime | None


@router.get("/customer-orgs/{org_id}/notifications", response_model=NotificationsOut)
async def list_notifications(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> NotificationsOut:
    """站内信，新的在前。"""
    await customer.load_org(session, org_id)
    roles = await require_org(request, session, principal, org_id, "customer_org", "read")
    member = await member_of(session, principal)
    if member is not None and member.customer_org_id != org_id:
        member = None
    rows = await session.scalars(
        select(CustomerNotification)
        .where(CustomerNotification.customer_org_id == org_id)
        .order_by(CustomerNotification.created_at.desc())
        .limit(limit)
    )
    watermark = member.notifications_read_at if member else None
    items = [
        NotificationOut(
            id=n.id,
            kind=n.kind,
            title="组织风险提醒" if n.kind == "usage_risk" and "org_member" in roles else n.title,
            body="请联系组织管理员核对额度与调用。"
            if n.kind == "usage_risk" and "org_member" in roles
            else n.body,
            created_at=n.created_at,
            unread=member is not None and (watermark is None or n.created_at > watermark),
        )
        for n in rows
    ]
    unread = await notifications.unread_count(session, member) if member else 0
    return NotificationsOut(items=items, unread=unread)


@router.post("/customer-orgs/{org_id}/notifications/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_notifications_read(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> None:
    """把本组织的站内信全部标为已读（只影响当前成员）。"""
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "read")
    member = await member_of(session, principal)
    if member is None or member.customer_org_id != org_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only members can mark notifications read")
    await notifications.mark_read(session, member)
    await session.commit()


class NotificationSettingsOut(BaseModel):
    # 组织自设的余额提醒阈值（微元）：空表示用平台默认，0 表示不提醒
    low_balance_threshold_micros: int | None
    default_low_balance_threshold_micros: int
    effective_low_balance_threshold_micros: int
    # 余额提醒只对没有授信的组织生效；有授信的组织改为授信将用尽提醒
    low_balance_applies: bool
    credit_alert_ratio: float
    plan_expiry_notice_days: int


class NotificationSettingsIn(BaseModel):
    low_balance_threshold_micros: int | None = Field(default=None, ge=0, le=10_000_000_000_000)


def _settings_out(org: CustomerOrg, settings: Settings) -> NotificationSettingsOut:
    return NotificationSettingsOut(
        low_balance_threshold_micros=org.low_balance_threshold_micros,
        default_low_balance_threshold_micros=settings.low_balance_threshold_micros,
        effective_low_balance_threshold_micros=alerts.low_balance_threshold(org, settings),
        low_balance_applies=org.credit_limit_micros == 0,
        credit_alert_ratio=settings.credit_alert_ratio,
        plan_expiry_notice_days=settings.plan_expiry_notice_days,
    )


@router.get("/customer-orgs/{org_id}/notification-settings", response_model=NotificationSettingsOut)
async def get_notification_settings(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> NotificationSettingsOut:
    org = await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "read")
    return _settings_out(org, request.app.state.settings)


@router.put("/customer-orgs/{org_id}/notification-settings", response_model=NotificationSettingsOut)
async def put_notification_settings(
    org_id: uuid.UUID,
    body: NotificationSettingsIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> NotificationSettingsOut:
    """组织管理员设余额提醒阈值；改了阈值重新计提醒，低于新阈值的下次扫描时提醒一次。"""
    await require_org(request, session, principal, org_id, "customer_org", "manage_contact")
    org = await customer.load_org(session, org_id, lock=True)
    before = {"low_balance_threshold_micros": org.low_balance_threshold_micros}
    if body.low_balance_threshold_micros != org.low_balance_threshold_micros:
        org.low_balance_threshold_micros = body.low_balance_threshold_micros
        org.low_balance_alerted_at = None
        await audit.append(
            session,
            actor,
            "customer_org.notification_settings",
            "customer_org",
            str(org.id),
            before=before,
            after={"low_balance_threshold_micros": org.low_balance_threshold_micros},
        )
    await session.commit()
    return _settings_out(org, request.app.state.settings)


@router.get("/customer-orgs/{org_id}/email-messages", response_model=list[EmailMessageOut])
async def org_email_messages(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[EmailMessage]:
    """本组织的通知邮件记录（收件人脱敏）。"""
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "read")
    query = (
        select(EmailMessage)
        .where(EmailMessage.customer_org_id == org_id)
        .order_by(EmailMessage.created_at.desc())
        .limit(100)
    )
    return list((await session.scalars(query)).all())


@router.get("/email-messages", response_model=list[EmailMessageOut])
async def list_email_messages(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    status_: Annotated[
        Literal["pending", "sent", "failed", "skipped"] | None, Query(alias="status")
    ] = None,
    customer_org_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[EmailMessage]:
    """运营：通知邮件发送记录（排查 SMTP 故障、管理员没有已验证邮箱）。"""
    await require(request, session, principal, None, "notification", "read")
    query = select(EmailMessage).order_by(EmailMessage.created_at.desc()).limit(limit)
    if status_:
        query = query.where(EmailMessage.status == status_)
    if customer_org_id:
        query = query.where(EmailMessage.customer_org_id == customer_org_id)
    return list((await session.scalars(query)).all())


class TokenActivityHour(BaseModel):
    hour: datetime
    calls: int
    failed: int
    micros: int


@router.get("/customer-orgs/{org_id}/tokens/{token_id}/activity")
async def token_activity(
    org_id: uuid.UUID,
    token_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    observed_at: AwareDatetime | None = None,
) -> list[TokenActivityHour]:
    roles = await require_org(request, session, principal, org_id, "customer_org", "read")
    member = await member_of(session, principal)
    token = await session.get(ApiToken, token_id)
    if (
        not member
        or member.customer_org_id != org_id
        or not token
        or token.customer_org_id != org_id
        or ("org_admin" not in roles and member.id != token.member_id)
    ):
        raise HTTPException(404, "未找到可查看的令牌")
    end = observed_at or datetime.now(UTC)
    rows = await session.execute(
        text("""
        SELECT times.hour,count(u.id) AS calls,
        count(u.id) FILTER(WHERE NOT u.succeeded) AS failed,
        coalesce(sum(u.bill_micros),0) AS micros
        FROM generate_series(CAST(:until AS timestamptz)-interval '24 hours',
          CAST(:until AS timestamptz)-interval '1 hour',interval '1 hour') times(hour)
        LEFT JOIN usage_record u ON u.customer_org_id=:org AND u.token_id=:token
           AND u.occurred_at>times.hour AND u.occurred_at<=times.hour+interval '1 hour'
        GROUP BY times.hour ORDER BY times.hour
    """),
        {"until": end, "org": org_id, "token": str(token_id)},
    )
    return [TokenActivityHour.model_validate(row) for row in rows.mappings()]
