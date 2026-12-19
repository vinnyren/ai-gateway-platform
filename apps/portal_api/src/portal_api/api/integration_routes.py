"""工作台的组件配置摘要和渠道计量告警规则。部署参数和供应商凭据不出服务端。"""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from portal_api import audit, channels, platform_settings
from portal_api.api import probe_routes
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.settings import Settings

router = APIRouter(prefix="/api/v1/integrations")


class IntegrationSummary(BaseModel):
    health: channels.HealthPolicy
    report_timezone: str
    customer_login: bool
    channel_encryption: bool
    object_storage_credentials: bool
    audit_anchor_days: int
    usage_record_days: int
    email_configured: bool
    sms_configured: bool


class PolicyChange(BaseModel):
    previous: channels.HealthPolicy
    policy: channels.HealthPolicy
    note: str = Field(min_length=1, max_length=300, pattern=r"\S")


async def _access(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "integration", "read")


@router.get("")
async def summary(
    request: Request, session: SessionDep, principal: PrincipalDep, actor: ActorDep
) -> IntegrationSummary:
    await _access(request, session, principal)
    settings: Settings = request.app.state.settings
    result = IntegrationSummary(
        health=await channels.health_policy(session),
        report_timezone=settings.report_timezone,
        customer_login=bool(settings.oidc_customer_issuer),
        channel_encryption=request.app.state.channel_box is not None,
        object_storage_credentials=bool(settings.s3_access_key and settings.s3_secret_key),
        audit_anchor_days=settings.audit_anchor_retention_days,
        usage_record_days=settings.usage_record_retention_days,
        email_configured=bool(settings.smtp_host and settings.smtp_from),
        sms_configured=bool(settings.sms_suppliers),
    )
    await audit.append(session, actor, "integration.read", "platform_setting", "integrations")
    await session.commit()
    return result


@router.put("/channel-health")
async def update_policy(
    body: PolicyChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> channels.HealthPolicy:
    await _access(request, session, principal)
    await require(request, session, principal, None, "integration", "manage")
    # 首次写入时平台参数可能尚不存在，使用事务级锁保证整组比较与写入不可交错。
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('portal.channel-health'))"))
    current = await channels.health_policy(session)
    if current != body.previous:
        raise HTTPException(409, "规则已变更，请刷新后核对")
    for name, value in body.policy.model_dump().items():
        if value != getattr(current, name):
            await platform_settings.set_int(
                session,
                actor,
                channels.HEALTH_PREFIX + name,
                value,
                getattr(current, name),
                body.note.strip(),
            )
    await session.commit()
    return body.policy


router.include_router(probe_routes.router)
