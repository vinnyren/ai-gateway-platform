"""会话治理及独立身份源的双人应急准入。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from portal_api import audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep
from portal_api.auth import Principal, verified_session
from portal_api.models import PortalSession, RecoveryGrant
from portal_api.sessions import require_grant

router = APIRouter()


class Device(BaseModel):
    id: str
    current: bool
    stable: bool
    device: str
    peer: str
    last_seen: datetime
    expires_at: datetime
    trusted: bool
    changed: bool


@router.get("/me/sessions")
async def devices(principal: PrincipalDep, session: SessionDep) -> list[Device]:
    rows = await session.scalars(
        select(PortalSession)
        .where(
            PortalSession.subject == principal.subject,
            PortalSession.realm == principal.realm,
            ~PortalSession.revoked,
            PortalSession.expires_at > datetime.now(UTC),
        )
        .order_by(PortalSession.last_seen.desc())
    )
    return [
        Device(
            id=r.id,
            current=r.id == principal.session_id,
            stable=r.stable,
            device=r.device,
            peer=r.peer,
            last_seen=r.last_seen,
            expires_at=r.expires_at,
            trusted=r.trusted,
            changed=r.changed,
        )
        for r in rows
    ]


@router.post("/me/sessions/{uid}/{action}", status_code=204)
async def change_device(
    uid: str,
    action: Literal["trust", "untrust", "revoke"],
    principal: PrincipalDep,
    actor: ActorDep,
    session: SessionDep,
) -> None:
    row = await session.get(PortalSession, uid, with_for_update=True)
    if not row or row.realm != principal.realm or row.subject != principal.subject:
        raise HTTPException(404, "找不到会话")
    if action == "trust" and (row.revoked or row.id != principal.session_id):
        raise HTTPException(403, "仅可确认当前设备")
    if action == "revoke":
        row.revoked = True
    row.trusted = action == "trust"
    if row.trusted:
        row.changed = False
    await audit.append(session, actor, "session." + action, "portal_session", uid)
    await session.commit()


async def recovery_user(request: Request) -> Principal:
    principal = await verified_session(request)
    if not principal.recovery:
        raise HTTPException(403, "仅用于独立应急身份源")
    return principal


RecoveryDep = Annotated[Principal, Depends(recovery_user)]


class RecoveryItem(BaseModel):
    id: uuid.UUID
    requester: str
    checker: str | None
    mine: bool
    reason: str
    expires_at: datetime


class RecoveryState(BaseModel):
    active: bool
    grants: list[RecoveryItem]


class RecoveryRequest(BaseModel):
    reason: str = Field(max_length=300, min_length=3, pattern=r"\S")


@router.get("/recovery")
async def pending(session: SessionDep, user: RecoveryDep, request: Request) -> RecoveryState:
    rows = await session.scalars(
        select(RecoveryGrant)
        .where(RecoveryGrant.expires_at > datetime.now(UTC), ~RecoveryGrant.revoked)
        .order_by(RecoveryGrant.expires_at.desc())
    )
    try:
        await require_grant(session, user, request.app.state.settings)
    except HTTPException:
        active = False
    else:
        active = True
    return RecoveryState(
        active=active,
        grants=[
            RecoveryItem(
                id=r.id,
                requester=r.requester,
                checker=r.checker,
                mine=r.requester == user.subject,
                reason=r.reason,
                expires_at=r.expires_at,
            )
            for r in rows
        ],
    )


@router.post("/recovery", status_code=204)
async def apply_recovery(session: SessionDep, user: RecoveryDep, body: RecoveryRequest) -> None:
    now = datetime.now(UTC)
    assert user.expires_at
    await session.get(PortalSession, user.session_id, with_for_update=True)
    if await session.scalar(
        select(RecoveryGrant.id).where(
            RecoveryGrant.applicant_session == user.session_id,
            ~RecoveryGrant.revoked,
            RecoveryGrant.expires_at > now,
        )
    ):
        raise HTTPException(409, "该会话已有申请")
    row = RecoveryGrant(
        id=uuid.uuid4(),
        requester=user.subject,
        applicant_session=user.session_id,
        reason=body.reason,
        expires_at=min(user.expires_at, now + timedelta(minutes=10)),
    )
    session.add(row)
    await audit.append(
        session,
        audit.Actor(user.subject, "recovery"),
        "recovery.request",
        "recovery",
        str(row.id),
        after={"until": row.expires_at},
        note=body.reason,
    )
    await session.commit()


@router.post("/recovery/{uid}/{action}", status_code=204)
async def decide_recovery(
    uid: uuid.UUID, action: Literal["approve", "revoke"], session: SessionDep, user: RecoveryDep
) -> None:
    row = await session.get(RecoveryGrant, uid, with_for_update=True)
    if not row or row.revoked or row.expires_at <= datetime.now(UTC):
        raise HTTPException(409, "应急申请已失效")
    if action == "approve":
        if row.checker or row.requester == user.subject:
            raise HTTPException(403, "需要另一名管理员复核，且不可重复批准")
        assert user.expires_at
        row.checker = user.subject
        row.checker_session = user.session_id
        row.expires_at = min(row.expires_at, user.expires_at)
    else:
        row.revoked = True
    await audit.append(
        session,
        audit.Actor(user.subject, "recovery"),
        "recovery." + action,
        "recovery",
        str(row.id),
        after={"requester": row.requester, "until": row.expires_at},
    )
    await session.commit()
