"""客户组织与成员（方案 5.1、5.9、7.1）。

生命周期：

    注册（customer realm 账号自助）→ pending ──开户──▶ active
    active ──▶ frozen / overdue_suspended / closed

- 开户须同时满足：合规角色已打开「客户组织开户」开关（合规确认单与留存期限法务签字后才打开，
  方案 13.2）；预付费客户组织实名已通过。后付费客户组织由运营开户，授信另走审批（方案 5.9）
- 开户时建立 LiteLLM team（org-<uuid>），之后才能签发令牌
- 一个 customer realm 账号只能属于一个客户组织
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api import audit, compliance
from portal_api.models import (
    ApiToken,
    BillingMode,
    CustomerOrg,
    CustomerOrgStatus,
    KycStatus,
    Member,
    MemberStatus,
    PlatformFlag,
)
from portal_api.offboarding import revoke_all_tokens
from portal_api.projection import project_customer_org, team_id_for_org
from portal_api.settings import Settings

ONBOARDING_FLAG = compliance.ONBOARDING_FLAG


def org_state(org: CustomerOrg) -> dict[str, Any]:
    return {
        "name": org.name,
        "status": org.status,
        "billing_mode": org.billing_mode,
        "price_tier": org.price_tier,
        "credit_limit_micros": org.credit_limit_micros,
        "kyc_status": org.kyc_status,
    }


def member_state(member: Member) -> dict[str, Any]:
    return {
        "customer_org_id": member.customer_org_id,
        "idp_subject": member.idp_subject,
        "display_name": member.display_name,
        "role": member.role,
        "status": member.status,
    }


async def onboarding_enabled(session: AsyncSession, retention_months: int) -> bool:
    flag = await session.get(PlatformFlag, ONBOARDING_FLAG)
    if flag is None or not flag.enabled:
        return False
    return compliance.readiness(await compliance.signoffs(session), retention_months).ready


async def set_onboarding(
    session: AsyncSession, actor: audit.Actor, enabled: bool, note: str, retention_months: int
) -> PlatformFlag:
    """打开前要求合规确认单签齐（compliance.ensure_ready）；关闭随时可以。"""
    await compliance.lock_onboarding(session)
    if enabled:
        await compliance.ensure_ready(session, retention_months)
    flag = await session.get(PlatformFlag, ONBOARDING_FLAG, with_for_update=True)
    before = {"enabled": flag.enabled if flag else False}
    if flag is None:
        flag = PlatformFlag(name=ONBOARDING_FLAG, enabled=enabled, updated_by=actor.subject)
        session.add(flag)
    else:
        flag.enabled = enabled
        flag.updated_by = actor.subject
    await session.flush()
    await audit.append(
        session,
        actor,
        "platform_flag.set",
        "platform_flag",
        ONBOARDING_FLAG,
        before=before,
        after={"enabled": enabled},
        note=note,
    )
    return flag


async def load_org(
    session: AsyncSession, org_id: uuid.UUID, *, lock: bool = False, share: bool = False
) -> CustomerOrg:
    with_for_update: bool | dict[str, bool] = {"read": True} if share else lock
    org = await session.get(
        CustomerOrg, org_id, with_for_update=with_for_update, populate_existing=lock or share
    )
    if org is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "customer org not found")
    return org


async def open_org(
    session: AsyncSession,
    litellm: LiteLLMAdmin,
    actor: audit.Actor,
    org_id: uuid.UUID,
    *,
    retention_months: int,
) -> CustomerOrg:
    """开户：校验开关与实名 → 建 team → 置 active。调用方提交；网关失败时抛 LiteLLMAdminError。"""
    await compliance.lock_onboarding(session, shared=True)
    if not await onboarding_enabled(session, retention_months):
        raise HTTPException(status.HTTP_409_CONFLICT, "customer onboarding is not enabled")
    org = await load_org(session, org_id, lock=True)
    if org.status != CustomerOrgStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, f"customer org is {org.status}")
    if org.billing_mode == BillingMode.PREPAID and org.kyc_status != KycStatus.VERIFIED:
        raise HTTPException(status.HTTP_409_CONFLICT, "real-name verification is not complete")
    before = org_state(org)
    # 先建 team 再改状态：team 是幂等覆盖，提交失败时重试开户即可
    await project_customer_org(litellm, org)
    org.status = CustomerOrgStatus.ACTIVE
    org.litellm_team_id = team_id_for_org(org.id)
    org.opened_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "customer_org.open",
        "customer_org",
        str(org.id),
        before=before,
        after=org_state(org),
    )
    return org


async def disable_member(
    session: AsyncSession,
    litellm: LiteLLMAdmin,
    actor: audit.Actor,
    member_id: uuid.UUID,
    note: str,
    settings: Settings | None = None,
) -> Member:
    """停用成员并吊销其全部令牌（含签发中的），在调用方事务内；网关失败时抛 LiteLLMAdminError。"""
    member = await session.get(Member, member_id, with_for_update=True, populate_existing=True)
    if member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "member not found")
    if member.status != MemberStatus.ACTIVE:
        return member
    tokens = await revoke_all_tokens(
        session,
        litellm,
        actor,
        ApiToken.member_id == member_id,
        note=f"member disabled: {note}",
        settings=settings,
    )
    before = member_state(member)
    member.status = MemberStatus.DISABLED
    await audit.append(
        session,
        actor,
        "member.disable",
        "member",
        str(member.id),
        before=before,
        after=member_state(member),
        note=f"{note}; tokens revoked: {len(tokens)}",
    )
    return member
