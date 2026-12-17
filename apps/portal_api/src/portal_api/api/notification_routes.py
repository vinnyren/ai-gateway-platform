"""客户通知：站内信（组织成员查看、标记已读）与通知邮件发送记录（运营排查）。"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from portal_api import customer, notifications
from portal_api.api.deps import PrincipalDep, SessionDep, require, require_org
from portal_api.authz import member_of
from portal_api.models import CustomerNotification, EmailMessage

router = APIRouter(prefix="/api/v1", tags=["notifications"])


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
    await require_org(request, session, principal, org_id, "customer_org", "read")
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
            title=n.title,
            body=n.body,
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
