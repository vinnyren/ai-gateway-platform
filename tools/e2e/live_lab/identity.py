"""Keep real experimentation separate from all seeded departments and customers."""

import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.models import (
    ApiToken,
    StaffAccount,
    StaffRole,
    StaffRoleMember,
    StaffRolePermission,
)
from portal_api.probes.receipts import PLANS

ACTIONS = ("read", "manage", "invoke")


async def checkpoint_access(app: Any, session: AsyncSession) -> dict[str, Any]:
    """When rebuilding the demo, never reopen access that the holder disabled."""
    from . import active

    identity = app.state.live_identity
    owner = app.state.live_owner
    permissions = set(
        await session.scalars(
            select(StaffRolePermission.permission)
            .join(StaffRole, StaffRole.id == StaffRolePermission.role_id)
            .join(StaffRoleMember, StaffRoleMember.role_id == StaffRole.id)
            .join(StaffAccount, StaffAccount.id == StaffRoleMember.account_id)
            .where(
                StaffAccount.idp_subject == owner,
                StaffAccount.disabled.is_(False),
                StaffRole.code == "personal_plans",
                StaffRole.data_scope == "all",
            )
        )
    )
    token = await session.get(ApiToken, uuid.UUID(identity["token_id"]))
    models = [m for m in (token.models if token else []) if m in app.state.internal_models.models]
    return dict(
        enabled=bool(models) and await active(session, identity, owner),
        models=models,
        actions=[a for a in ACTIONS if "personal_plan:" + a in permissions],
    )


async def grant_default(app: Any, subject: str, actions: list[str]) -> None:
    # A regular editable staff role, not an authorization exception for a named account.
    async with app.state.sessionmaker.begin() as session:
        account = (
            await session.scalars(select(StaffAccount).where(StaffAccount.idp_subject == subject))
        ).one()
        role = StaffRole(
            code="personal_plans",
            name="个人套餐管理",
            data_scope="all",
            remark="仅授予本机套餐持有人。查看、配置和真实调用分别授权，需同时具有对应菜单权限。",
        )
        session.add(role)
        await session.flush()
        session.add_all(
            [
                StaffRolePermission(role_id=role.id, permission="personal_plan:" + action)
                for action in ACTIONS
                if action in actions
            ]
        )
        if actions:
            session.add(
                StaffRoleMember(role_id=role.id, account_id=account.id, granted_by="demo-seed")
            )


async def seed_identity(app: Any, idp: Any, base_url: str) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=base_url,
        headers=idp.headers("staff", "admin"),
    ) as client:

        async def create(path: str, **data: Any) -> str:
            r = await client.post("/api/v1/departments" + path, json=data)
            r.raise_for_status()
            return str(r.json()["id"])

        who = await client.get("/api/v1/me")
        who.raise_for_status()
        subject = who.json()["subject"]
        from .bootstrap import load, restore

        app.state.live_owner = subject
        policy = load(app.state.live_root).get("access", {})
        await grant_default(app, subject, policy.get("actions", list(ACTIONS)))
        allowed_models = ["exp/" + key for key in PLANS]
        permitted = [m for m in allowed_models if m in policy.get("models", allowed_models)]
        dept = await create("", name="个人套餐内测")
        prefix = "/" + dept
        access = await client.put(
            "/api/v1/departments" + prefix + "/experiment-access",
            json=dict(enabled=True, note="仅本机管理员使用个人编程套餐"),
        )
        access.raise_for_status()
        project = await create(prefix + "/projects", name="个人套餐 · Playground")
        employee = await create(
            prefix + "/employees", idp_subject=subject, display_name="本机管理员"
        )
        token = await create(
            prefix + "/tokens",
            employee_id=employee,
            project_id=project,
            alias="个人套餐 · 计量",
            environment="test",
            models=permitted or allowed_models,
            allowed_cidrs=["127.0.0.1/32"],
        )
        app.state.live_identity = dict(
            principal_id=dept, project_id=project, employee_id=employee, token_id=token
        )
        if not permitted or not policy.get("enabled", True):
            close = await client.put(
                "/api/v1/departments" + prefix + "/experiment-access",
                json=dict(enabled=False, note="沿用上次关闭的使用范围，须人工确认后重新开通"),
            )
            close.raise_for_status()

        await restore(app, client, idp, subject)
