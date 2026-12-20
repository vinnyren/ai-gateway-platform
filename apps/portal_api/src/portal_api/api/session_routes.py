"""会话治理及独立身份源的双人应急准入。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import parse_qs

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from portal_api import audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep
from portal_api.auth import AuthError, Principal, verified_session
from portal_api.models import PortalSession, RecoveryGrant
from portal_api.sessions import require_grant

router = APIRouter()


@router.post("/oidc/backchannel-logout", include_in_schema=False)
async def backchannel_logout(request: Request, session: SessionDep) -> Response:
    """以完整会话标识幂等撤销。通知先于首次门户访问时，也必须挡住后续登录。"""
    mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if mime != "application/x-www-form-urlencoded":
        raise HTTPException(415, "需要表单编码的注销通知")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 32768:
            raise HTTPException(413, "注销通知过大")
        body.extend(chunk)
    settings = request.app.state.settings
    try:
        params = parse_qs(
            body.decode("ascii"), strict_parsing=True, max_num_fields=8, keep_blank_values=True
        )
        (token,) = params["logout_token"]
        event = await request.app.state.token_verifier.verify_logout(token, settings.web_client_id)
    except (ValueError, KeyError, AuthError) as exc:
        raise HTTPException(400, "注销通知无效") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(503, "暂时无法验证注销通知") from exc
    realm, subject = event.realm, event.subject
    if realm == "recovery":
        realm = "staff"
        subject = settings.recovery_accounts.get(subject)
        if not subject:
            return Response(headers={"Cache-Control": "no-store"})
    now = datetime.now(UTC)
    uid = await session.scalar(
        insert(PortalSession)
        .values(
            id=event.session_id,
            realm=realm,
            subject=subject,
            stable=True,
            peer="",
            device="",
            first_seen=now,
            last_seen=now,
            expires_at=now,
            revoked=True,
        )
        .on_conflict_do_update(
            index_elements=[PortalSession.id],
            set_={"revoked": True, "trusted": False},
            where=~PortalSession.revoked,
        )
        .returning(PortalSession.id)
    )
    if uid:
        await audit.append(
            session, audit.Actor(subject, event.realm), "session.idp_logout", "portal_session", uid
        )
    await session.commit()
    return Response(headers={"Cache-Control": "no-store"})


class Device(BaseModel):
    mfa: bool | None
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
            mfa=principal.mfa if r.id == principal.session_id else None,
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
