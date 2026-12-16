"""短信（白牌交付）：客户组织联系手机验证、组织的通知记录、运营查看发送记录与维护黑名单。"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from gw_sms import mask_phone
from portal_api import audit, customer, sms
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import CustomerOrgOut
from portal_api.models import CustomerOrg, SmsMessage

router = APIRouter(prefix="/api/v1", tags=["sms"])


def get_sms(request: Request) -> sms.Sms:
    service: sms.Sms = request.app.state.sms
    return service


SmsDep = Annotated[sms.Sms, Depends(get_sms)]

Phone = Annotated[str, Field(min_length=5, max_length=20)]


class PhoneCodeIn(BaseModel):
    phone: Phone


class PhoneCodeOut(BaseModel):
    expires_in_s: int


class ContactPhoneIn(BaseModel):
    phone: Phone
    code: str = Field(min_length=4, max_length=8)


class SmsMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    customer_org_id: uuid.UUID | None
    template: str
    phone_masked: str
    status: str
    attempts: int
    config_id: str | None
    result_code: str | None
    error: str | None
    created_at: datetime
    sent_at: datetime | None


class BlacklistIn(BaseModel):
    phones: list[Phone] = Field(min_length=1, max_length=100)
    note: str = Field(min_length=1, max_length=200)


@router.post(
    "/customer-orgs/{org_id}/contact-phone/code",
    response_model=PhoneCodeOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def send_contact_code(
    org_id: uuid.UUID,
    body: PhoneCodeIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    service: SmsDep,
) -> PhoneCodeOut:
    org = await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "manage_contact")
    await sms.send_code(session, service, org, body.phone, actor)
    await session.commit()
    return PhoneCodeOut(expires_in_s=service.settings.sms_code_ttl_s)


@router.put("/customer-orgs/{org_id}/contact-phone", response_model=CustomerOrgOut)
async def set_contact_phone(
    org_id: uuid.UUID,
    body: ContactPhoneIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    service: SmsDep,
) -> CustomerOrg:
    await require_org(request, session, principal, org_id, "customer_org", "manage_contact")
    org = await customer.load_org(session, org_id, lock=True)
    await sms.verify_code(
        session,
        org,
        body.phone,
        body.code,
        actor,
        max_attempts=service.settings.sms_code_max_attempts,
    )
    await session.commit()
    return org


@router.get("/customer-orgs/{org_id}/sms-messages", response_model=list[SmsMessageOut])
async def org_messages(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[SmsMessage]:
    """本组织收到的短信记录（号码脱敏，不含正文变量）。"""
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "read")
    query = (
        select(SmsMessage)
        .where(SmsMessage.customer_org_id == org_id)
        .order_by(SmsMessage.created_at.desc())
        .limit(100)
    )
    return list((await session.scalars(query)).all())


@router.get("/sms-messages", response_model=list[SmsMessageOut])
async def list_messages(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    status_: Annotated[
        Literal["pending", "sent", "failed", "skipped"] | None, Query(alias="status")
    ] = None,
    customer_org_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[SmsMessage]:
    """运营：发送记录（排查厂商故障、限额拦截）。"""
    await require(request, session, principal, None, "sms", "read")
    query = select(SmsMessage).order_by(SmsMessage.created_at.desc()).limit(limit)
    if status_:
        query = query.where(SmsMessage.status == status_)
    if customer_org_id:
        query = query.where(SmsMessage.customer_org_id == customer_org_id)
    return list((await session.scalars(query)).all())


@router.post("/sms-blacklist", status_code=status.HTTP_204_NO_CONTENT)
async def add_blacklist(
    body: BlacklistIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    service: SmsDep,
) -> None:
    await require(request, session, principal, None, "sms", "manage")
    await service.blacklist.add(body.phones)
    await _audit_blacklist(session, actor, "sms.blacklist_add", body)


@router.post("/sms-blacklist/remove", status_code=status.HTTP_204_NO_CONTENT)
async def remove_blacklist(
    body: BlacklistIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    service: SmsDep,
) -> None:
    await require(request, session, principal, None, "sms", "manage")
    await service.blacklist.remove(body.phones)
    await _audit_blacklist(session, actor, "sms.blacklist_remove", body)


async def _audit_blacklist(
    session: SessionDep, actor: audit.Actor, action: str, body: BlacklistIn
) -> None:
    await audit.append(
        session,
        actor,
        action,
        "sms_blacklist",
        "global",
        after={"phones": sorted(mask_phone(p) for p in body.phones)},
        note=body.note,
    )
    await session.commit()
