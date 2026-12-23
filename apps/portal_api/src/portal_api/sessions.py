"""在 JWT 验签后跟踪门户会话。设备信任仅用于提醒，不替代 MFA 或授权。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.auth import STAFF_REALM, Principal
from portal_api.models import PortalSession, RecoveryGrant, StaffAccount
from portal_api.settings import Settings


async def _admin(db: AsyncSession, subject: str, settings: Settings) -> bool:
    if subject not in settings.recovery_accounts.values():
        return False
    account = await db.scalar(select(StaffAccount).where(StaffAccount.idp_subject == subject))
    return bool(account and not account.disabled and "platform_admin" in account.idp_roles)


async def register_session(request: Request, principal: Principal) -> Principal:
    settings = request.app.state.settings
    now = datetime.now(UTC)
    if not principal.session_id or not principal.expires_at:
        raise HTTPException(401, "缺少已验证的会话")
    async with request.app.state.sessionmaker() as db, db.begin():
        if principal.recovery:
            subject = settings.recovery_accounts.get(principal.subject)
            if not (
                settings.recovery_issuer
                and subject
                and principal.stable
                and principal.mfa
                and "platform_admin" in principal.platform_roles
                and principal.expires_at > now
                and await _admin(db, subject, settings)
            ):
                raise HTTPException(403, "需要预先指定且通过多因素验证的应急管理员")
            principal = replace(
                principal,
                subject=subject,
                realm=STAFF_REALM,
                platform_roles=frozenset({"platform_admin"}),
                groups=(),
                email=None,
                name=None,
            )
        device = request.headers.get("user-agent", "")[:180]
        peer = request.client.host[:128] if request.client else ""
        uid = principal.session_id
        prev = await db.get(PortalSession, uid)
        if not prev:
            changed = await db.scalar(
                select(PortalSession.id)
                .where(
                    PortalSession.realm == principal.realm,
                    PortalSession.subject == principal.subject,
                    PortalSession.last_seen > now - timedelta(days=30),
                    (PortalSession.peer != peer) | (PortalSession.device != device),
                )
                .limit(1)
            )
            await db.execute(
                insert(PortalSession)
                .values(
                    id=uid,
                    realm=principal.realm,
                    subject=principal.subject,
                    stable=principal.stable,
                    peer=peer,
                    device=device,
                    first_seen=now,
                    last_seen=now,
                    expires_at=principal.expires_at,
                    changed=bool(changed),
                )
                .on_conflict_do_nothing()
            )
            prev = await db.get(PortalSession, uid)
        if (
            not prev
            or prev.revoked
            or (prev.realm, prev.subject) != (principal.realm, principal.subject)
        ):
            raise HTTPException(401, "会话已注销，请重新登录")
        if prev.device != device or prev.peer != peer:
            prev.changed = True
            prev.trusted = False
            prev.peer = peer
            prev.device = device
        if prev.last_seen < now - timedelta(minutes=1):
            prev.last_seen = now
        if principal.expires_at and principal.expires_at > prev.expires_at:
            prev.expires_at = principal.expires_at
    return principal


async def require_grant(db: AsyncSession, principal: Principal, settings: Settings) -> None:
    now = datetime.now(UTC)
    grant = await db.scalar(
        select(RecoveryGrant)
        .join(PortalSession, PortalSession.id == RecoveryGrant.checker_session)
        .where(
            RecoveryGrant.applicant_session == principal.session_id,
            RecoveryGrant.requester == principal.subject,
            RecoveryGrant.expires_at > now,
            ~RecoveryGrant.revoked,
            PortalSession.expires_at > now,
            ~PortalSession.revoked,
            PortalSession.subject == RecoveryGrant.checker,
        )
    )
    if not grant or not grant.checker or not await _admin(db, grant.checker, settings):
        raise HTTPException(403, "需要另一名管理员在有效期内复核应急会话")
