import uuid
from collections.abc import AsyncIterator
from typing import Annotated

import casbin
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api import audit
from portal_api.auth import Principal, current_principal
from portal_api.authz import allowed, roles_in, roles_in_org


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        if getattr(request.app.state, "inference_client", None) is not None:
            session.info["real_gateway"] = True
            session.info["local_artifact"] = request.app.state.settings.local_artifact
        yield session


def get_litellm(request: Request) -> LiteLLMAdmin:
    admin: LiteLLMAdmin = request.app.state.litellm
    return admin


def get_actor(
    request: Request, principal: Annotated[Principal, Depends(current_principal)]
) -> audit.Actor:
    return audit.Actor(
        subject=principal.subject,
        realm=principal.realm,
        request_id=request.headers.get("x-request-id"),
        groups=principal.groups,
        mfa=principal.mfa,
        peer=request.client.host if request.client else "",
    )


def internal_control_enabled(request: Request) -> None:
    """内控模块（部门、预算、内容留存调阅、成本分摊）：白牌实例关闭时一律 404（ADR-0003）。"""
    if not request.app.state.settings.internal_control_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")


# 挂在内控接口的装饰器上：dependencies=INTERNAL_CONTROL
INTERNAL_CONTROL = [Depends(internal_control_enabled)]

SessionDep = Annotated[AsyncSession, Depends(get_session)]
PrincipalDep = Annotated[Principal, Depends(current_principal)]
ActorDep = Annotated[audit.Actor, Depends(get_actor)]
LiteLLMDep = Annotated[LiteLLMAdmin, Depends(get_litellm)]


async def require(
    request: Request,
    session: AsyncSession,
    principal: Principal,
    department_id: uuid.UUID | None,
    obj: str,
    act: str,
) -> set[str]:
    """校验权限，返回主体在该部门内的角色集合；无权限时 403。"""
    enforcer: casbin.Enforcer = request.app.state.enforcer
    roles = await roles_in(session, principal, department_id)
    if not allowed(enforcer, roles, obj, act):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "forbidden")
    return roles


async def require_org(
    request: Request,
    session: AsyncSession,
    principal: Principal,
    customer_org_id: uuid.UUID,
    obj: str,
    act: str,
) -> set[str]:
    """在客户组织域内校验权限，返回主体在该组织内的角色集合；无权限时 403。"""
    enforcer: casbin.Enforcer = request.app.state.enforcer
    roles = await roles_in_org(session, principal, customer_org_id)
    if not allowed(enforcer, roles, obj, act):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "forbidden")
    return roles
