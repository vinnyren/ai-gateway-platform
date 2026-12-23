"""后台权限（ADR-0022）：菜单下发、功能点目录、员工账号、自定义角色。

参考 foundation-platform（MIT）后端的员工、角色、菜单、数据范围接口，按本项目约定改写：
列表分页返回 ``{items, total}``，写操作全部入审计链。
"""

import uuid
from typing import Annotated

import casbin
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import staff
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.schemas import (
    AccountEmployeeOut,
    AccountIdsIn,
    BuiltinRoleOut,
    CatalogMenuOut,
    MenuNodeOut,
    Page,
    PointOut,
    ReasonIn,
    RoleRef,
    StaffAccountOut,
    StaffRoleIn,
    StaffRoleOut,
    StaffRolePatch,
)
from portal_api.auth import CUSTOMER_REALM, PLATFORM_ROLES, Principal
from portal_api.authz import all_permissions, member_of, role_permissions, staff_account
from portal_api.console_menu import INTERNAL_POINTS, ROOTS, Menu, MenuNode, visible_tree
from portal_api.models import (
    DataScope,
    Department,
    Employee,
    StaffAccount,
    StaffRole,
    StaffRoleMember,
    StaffRolePermission,
)

router = APIRouter(prefix="/api/v1", tags=["console"])


def _enforcer(request: Request) -> casbin.Enforcer:
    enforcer: casbin.Enforcer = request.app.state.enforcer
    return enforcer


def _http(exc: staff.StaffError) -> HTTPException:
    return HTTPException(exc.status, exc.detail)


# ---- 菜单与目录 ----


def _menu_out(node: MenuNode) -> MenuNodeOut:
    return MenuNodeOut(
        key=node.key,
        label=node.label,
        path=node.path,
        children=[_menu_out(c) for c in node.children],
    )


@router.get("/console/menus", response_model=list[MenuNodeOut])
async def console_menus(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[MenuNodeOut]:
    """当前账号可见的后台菜单树（只决定显示，接口照旧逐个校验）。"""
    if principal.realm == CUSTOMER_REALM:
        member = await member_of(session, principal)
        if member is None:
            return []
        grants = role_permissions(_enforcer(request), member.role.value)
        return [_menu_out(n) for n in visible_tree(grants, internal_control=False, customer=True)]
    granted = await all_permissions(session, _enforcer(request), principal)
    enabled = request.app.state.settings.internal_control_enabled
    return [_menu_out(n) for n in visible_tree(granted, internal_control=enabled)]


def _catalog_out(menu: Menu, enabled: bool) -> CatalogMenuOut:
    return CatalogMenuOut(
        key=menu.key,
        label=menu.label,
        path=menu.path,
        points=[
            PointOut(permission=p.permission, label=p.label, domain=p.domain, grantable=p.grantable)
            for p in menu.points
        ],
        children=[
            _catalog_out(c, enabled) for c in menu.children if enabled or not c.internal_control
        ],
        internal_control=menu.internal_control,
    )


@router.get("/console/catalog", response_model=list[CatalogMenuOut])
async def console_catalog(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[CatalogMenuOut]:
    """完整的菜单与功能点目录，供角色编辑页勾选。"""
    await require(request, session, principal, None, "staff_role", "read")
    return [_catalog_out(m, request.app.state.settings.internal_control_enabled) for m in ROOTS]


@router.get("/staff/builtin-roles", response_model=list[BuiltinRoleOut])
async def builtin_roles(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[BuiltinRoleOut]:
    """内置角色（Keycloak 授予）及其在 policy.csv 里的功能点，只读。"""
    await require(request, session, principal, None, "staff_role", "read")
    enforcer = _enforcer(request)
    return [
        BuiltinRoleOut(code=r, permissions=sorted(role_permissions(enforcer, r)))
        for r in sorted(PLATFORM_ROLES | {"dept_member", "dept_admin", "org_admin", "org_member"})
    ]


# ---- 员工账号 ----


async def _account_out(
    session: AsyncSession, accounts: list[StaffAccount]
) -> list[StaffAccountOut]:
    ids = [a.id for a in accounts]
    roles: dict[uuid.UUID, list[RoleRef]] = {i: [] for i in ids}
    for account_id, role in (
        await session.execute(
            select(StaffRoleMember.account_id, StaffRole)
            .join(StaffRole, StaffRole.id == StaffRoleMember.role_id)
            .where(StaffRoleMember.account_id.in_(ids))
            .order_by(StaffRole.name)
        )
    ).all():
        roles[account_id].append(RoleRef(id=role.id, code=role.code, name=role.name))
    employees: dict[str, AccountEmployeeOut] = {}
    for employee, department_name in (
        await session.execute(
            select(Employee, Department.name)
            .join(Department, Department.id == Employee.department_id)
            .where(Employee.idp_subject.in_([a.idp_subject for a in accounts]))
        )
    ).all():
        employees[employee.idp_subject] = AccountEmployeeOut(
            id=employee.id,
            display_name=employee.display_name,
            department_id=employee.department_id,
            department_name=department_name,
            status=employee.status.value,
        )
    return [
        StaffAccountOut(
            id=a.id,
            idp_subject=a.idp_subject,
            username=a.username,
            idp_roles=list(a.idp_roles or []),
            disabled=a.disabled,
            last_login_at=a.last_login_at,
            created_at=a.created_at,
            roles=roles[a.id],
            employee=employees.get(a.idp_subject),
        )
        for a in accounts
    ]


@router.get("/staff/accounts", response_model=Page[StaffAccountOut])
async def list_accounts(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    disabled: bool | None = None,
    role_id: uuid.UUID | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 20,
) -> Page[StaffAccountOut]:
    await require(request, session, principal, None, "staff_account", "read")
    query = select(StaffAccount)
    if q:
        like = f"%{q}%"
        query = query.where(
            or_(
                StaffAccount.username.ilike(like),
                StaffAccount.idp_subject.ilike(like),
                StaffAccount.idp_subject.in_(
                    select(Employee.idp_subject).where(Employee.display_name.ilike(like))
                ),
            )
        )
    if disabled is not None:
        query = query.where(StaffAccount.disabled == disabled)
    if role_id is not None:
        query = query.where(
            StaffAccount.id.in_(
                select(StaffRoleMember.account_id).where(StaffRoleMember.role_id == role_id)
            )
        )
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = await session.scalars(
        query.order_by(StaffAccount.username, StaffAccount.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return Page[StaffAccountOut](items=await _account_out(session, list(rows.all())), total=total)


async def _account(session: AsyncSession, account_id: uuid.UUID) -> StaffAccount:
    account = await session.get(StaffAccount, account_id, with_for_update=True)
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "account not found")
    return account


async def _set_disabled(
    request: Request,
    session: AsyncSession,
    principal: Principal,
    actor: ActorDep,
    account_id: uuid.UUID,
    body: ReasonIn,
    *,
    disabled: bool,
) -> StaffAccountOut:
    await require(request, session, principal, None, "staff_account", "manage")
    account = await _account(session, account_id)
    me = await staff_account(session, principal)
    try:
        await staff.set_disabled(session, actor, me, account, disabled=disabled, reason=body.reason)
    except staff.StaffError as exc:
        raise _http(exc) from exc
    await session.commit()
    return (await _account_out(session, [account]))[0]


@router.post("/staff/accounts/{account_id}/disable", response_model=StaffAccountOut)
async def disable_account(
    account_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> StaffAccountOut:
    """门户内停用账号（不动 Keycloak、不吊销网关令牌；员工离职仍走离职断权）。"""
    return await _set_disabled(request, session, principal, actor, account_id, body, disabled=True)


@router.post("/staff/accounts/{account_id}/enable", response_model=StaffAccountOut)
async def enable_account(
    account_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> StaffAccountOut:
    return await _set_disabled(request, session, principal, actor, account_id, body, disabled=False)


# ---- 自定义角色 ----


async def _role_out(session: AsyncSession, roles: list[StaffRole]) -> list[StaffRoleOut]:
    ids = [r.id for r in roles]
    perms: dict[uuid.UUID, list[str]] = {i: [] for i in ids}
    for role_id, permission in (
        await session.execute(
            select(StaffRolePermission.role_id, StaffRolePermission.permission)
            .where(StaffRolePermission.role_id.in_(ids))
            .order_by(StaffRolePermission.permission)
        )
    ).all():
        perms[role_id].append(permission)
    counts = dict(
        (
            await session.execute(
                select(StaffRoleMember.role_id, func.count())
                .where(StaffRoleMember.role_id.in_(ids))
                .group_by(StaffRoleMember.role_id)
            )
        ).all()
    )
    return [
        StaffRoleOut(
            id=r.id,
            code=r.code,
            name=r.name,
            remark=r.remark,
            data_scope=DataScope(r.data_scope),
            permissions=perms[r.id],
            scoped_permissions=staff.scope_note(r, perms[r.id]),
            member_count=counts.get(r.id, 0),
            updated_at=r.updated_at,
        )
        for r in roles
    ]


async def _role(session: AsyncSession, role_id: uuid.UUID) -> StaffRole:
    role = await session.get(StaffRole, role_id, with_for_update=True)
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "role not found")
    return role


async def _manager(
    request: Request, session: AsyncSession, principal: Principal
) -> tuple[set[str], StaffAccount | None]:
    """角色管理的前置：持有 staff_role:manage，返回其全局功能点与账号。"""
    await require(request, session, principal, None, "staff_role", "manage")
    held = await staff.global_permissions(session, _enforcer(request), principal)
    if not request.app.state.settings.internal_control_enabled:
        held -= INTERNAL_POINTS
    elif (
        getattr(request.app.state, "personal_lock", None) is not None
        and "channel:manage_experiment" in held
    ):
        # Dual-control bootstrap. Delegation to another account grants no access to this manager.
        held |= {"personal_plan:read", "personal_plan:manage", "personal_plan:invoke"}
    return held, await staff_account(session, principal)


@router.get("/staff/roles", response_model=list[StaffRoleOut])
async def list_roles(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[StaffRoleOut]:
    await require(request, session, principal, None, "staff_role", "read")
    rows = await session.scalars(select(StaffRole).order_by(StaffRole.name))
    return await _role_out(session, list(rows.all()))


@router.post("/staff/roles", response_model=StaffRoleOut, status_code=status.HTTP_201_CREATED)
async def create_role(
    body: StaffRoleIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> StaffRoleOut:
    held, _ = await _manager(request, session, principal)
    try:
        role = await staff.create_role(
            session,
            actor,
            held,
            code=body.code,
            name=body.name,
            remark=body.remark,
            data_scope=body.data_scope,
            permissions=body.permissions,
        )
    except staff.StaffError as exc:
        raise _http(exc) from exc
    await session.commit()
    return (await _role_out(session, [role]))[0]


@router.patch("/staff/roles/{role_id}", response_model=StaffRoleOut)
async def update_role(
    role_id: uuid.UUID,
    body: StaffRolePatch,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> StaffRoleOut:
    held, _ = await _manager(request, session, principal)
    role = await _role(session, role_id)
    try:
        await staff.update_role(
            session,
            actor,
            held,
            role,
            name=body.name,
            remark=body.remark,
            data_scope=body.data_scope,
            permissions=body.permissions,
        )
    except staff.StaffError as exc:
        raise _http(exc) from exc
    await session.commit()
    return (await _role_out(session, [role]))[0]


@router.delete("/staff/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(
    role_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Response:
    held, _ = await _manager(request, session, principal)
    role = await _role(session, role_id)
    try:
        await staff.delete_role(session, actor, held, role)
    except staff.StaffError as exc:
        raise _http(exc) from exc
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _members(
    request: Request,
    session: AsyncSession,
    principal: Principal,
    actor: ActorDep,
    role_id: uuid.UUID,
    body: AccountIdsIn,
    *,
    grant: bool,
) -> StaffRoleOut:
    held, me = await _manager(request, session, principal)
    role = await _role(session, role_id)
    try:
        await staff.change_members(session, actor, held, me, role, body.account_ids, grant=grant)
    except staff.StaffError as exc:
        raise _http(exc) from exc
    await session.commit()
    return (await _role_out(session, [role]))[0]


@router.post("/staff/roles/{role_id}/members", response_model=StaffRoleOut)
async def grant_role(
    role_id: uuid.UUID,
    body: AccountIdsIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> StaffRoleOut:
    return await _members(request, session, principal, actor, role_id, body, grant=True)


@router.post("/staff/roles/{role_id}/members/remove", response_model=StaffRoleOut)
async def revoke_role(
    role_id: uuid.UUID,
    body: AccountIdsIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> StaffRoleOut:
    return await _members(request, session, principal, actor, role_id, body, grant=False)
