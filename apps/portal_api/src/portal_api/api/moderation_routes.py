"""内容安全 API（方案 5.12）：关键词表、冻结阈值、命中记录、人工冻结与解除冻结申请。

解除冻结走通用审批（/api/v1/approvals/{id}/approve）。
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError

from portal_api import approvals, audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import (
    ApprovalOut,
    CustomerOrgOut,
    ModerationEventOut,
    ModerationSettingsIn,
    ModerationSettingsOut,
    ModerationTermIn,
    ModerationTermOut,
    NoteIn,
    ReasonIn,
)
from portal_api.customer import load_org
from portal_api.models import Approval, CustomerOrg, ModerationEvent, ModerationTerm
from portal_api.moderation import ORG_UNFREEZE, freeze, set_threshold, threshold

router = APIRouter(prefix="/api/v1", tags=["moderation"])


@router.get("/moderation/terms", response_model=list[ModerationTermOut])
async def list_terms(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ModerationTerm]:
    await require(request, session, principal, None, "moderation", "read")
    return list(await session.scalars(select(ModerationTerm).order_by(ModerationTerm.term)))


@router.post(
    "/moderation/terms", response_model=ModerationTermOut, status_code=status.HTTP_201_CREATED
)
async def add_term(
    body: ModerationTermIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ModerationTerm:
    await require(request, session, principal, None, "moderation", "manage_terms")
    term = ModerationTerm(term=body.term.strip(), label=body.label, created_by=actor.subject)
    session.add(term)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "term already exists") from exc
    await audit.append(
        session,
        actor,
        "moderation_term.add",
        "moderation_term",
        str(term.id),
        after={"term": term.term, "label": term.label},
        note=body.note,
    )
    await session.commit()
    return term


@router.delete("/moderation/terms/{term_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_term(
    term_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> None:
    await require(request, session, principal, None, "moderation", "manage_terms")
    term = await session.get(ModerationTerm, term_id, with_for_update=True)
    if term is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "term not found")
    await audit.append(
        session,
        actor,
        "moderation_term.delete",
        "moderation_term",
        str(term.id),
        before={"term": term.term, "label": term.label},
    )
    await session.delete(term)
    await session.commit()


@router.get("/moderation/settings", response_model=ModerationSettingsOut)
async def get_settings(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> ModerationSettingsOut:
    await require(request, session, principal, None, "moderation", "read")
    return ModerationSettingsOut(freeze_threshold=await threshold(session))


@router.put("/moderation/settings", response_model=ModerationSettingsOut)
async def put_settings(
    body: ModerationSettingsIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ModerationSettingsOut:
    await require(request, session, principal, None, "moderation", "configure")
    value = await set_threshold(session, actor, body.freeze_threshold, body.note)
    await session.commit()
    return ModerationSettingsOut(freeze_threshold=value)


def _events(org_id: uuid.UUID | None, since: datetime | None) -> Select[ModerationEvent]:
    query = select(ModerationEvent).order_by(ModerationEvent.occurred_at.desc()).limit(500)
    if org_id is not None:
        query = query.where(ModerationEvent.customer_org_id == org_id)
    if since is not None:
        query = query.where(ModerationEvent.occurred_at >= since)
    return query


@router.get("/moderation/events", response_model=list[ModerationEventOut])
async def list_events(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    customer_org_id: uuid.UUID | None = None,
    since: datetime | None = None,
) -> list[ModerationEvent]:
    await require(request, session, principal, None, "moderation", "read")
    return list(await session.scalars(_events(customer_org_id, since)))


@router.get("/customer-orgs/{org_id}/moderation-events", response_model=list[ModerationEventOut])
async def list_org_events(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    since: datetime | None = None,
) -> list[ModerationEvent]:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "moderation", "read_own")
    return list(await session.scalars(_events(org_id, since)))


@router.post("/customer-orgs/{org_id}/freeze", response_model=CustomerOrgOut)
async def freeze_org(
    org_id: uuid.UUID,
    body: NoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> CustomerOrg:
    await require(request, session, principal, None, "moderation", "freeze")
    org = await load_org(session, org_id, lock=True)
    await freeze(session, actor, org, body.note)
    await session.commit()
    return org


@router.post(
    "/customer-orgs/{org_id}/unfreeze-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_unfreeze(
    org_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *ORG_UNFREEZE.submit_permission)
    try:
        payload = approvals.parse_payload(ORG_UNFREEZE, {})
        approval = await approvals.submit(
            session, actor, ORG_UNFREEZE, str(org_id), payload, body.reason
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()
    return approval
