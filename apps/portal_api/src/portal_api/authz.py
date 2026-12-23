"""权限：Casbin 负责「角色 → 权限」，门户负责「主体在某部门内有哪些角色」。

角色来源：
- 平台级（platform_admin、finance、operations、auditor、compliance）：来自 staff realm 令牌，
  对所有部门与客户组织生效
- 部门域内：员工所属部门自动获得 dept_member；dept_admin 来自 role_binding 表
- 客户组织域内：成员表里的角色（org_admin / org_member），只认 customer realm 的主体
- 自定义角色（ADR-0022）：门户里授予员工账号，展开成 ``perm:obj:act`` 放进同一个角色集合；
  数据范围窄于「全部」时，部门域功能点只在范围内的部门上生效
- 员工账号在门户被停用：没有任何角色（内置角色也不认）

内置角色的策略文件 policy/policy.csv 随代码评审，任何权限变化都留在 Git 历史中。
"""

import uuid
from importlib import resources

import casbin
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.auth import CUSTOMER_REALM, STAFF_REALM, Principal
from portal_api.console_menu import DEPARTMENT_DOMAIN, GLOBAL_ONLY
from portal_api.models import (
    DataScope,
    Department,
    Employee,
    EmployeeStatus,
    Member,
    MemberStatus,
    RoleBinding,
    StaffAccount,
    StaffRole,
    StaffRoleMember,
    StaffRolePermission,
)

CUSTOM = "perm:"
# 员工侧自定义角色里的「查看客户组织」：列表类接口据此给出组织级（而非成员本人）视图
ORG_READ = CUSTOM + "customer_org:read"


def load_enforcer() -> casbin.Enforcer:
    pkg = resources.files("portal_api.policy")
    with (
        resources.as_file(pkg / "model.conf") as model,
        resources.as_file(pkg / "policy.csv") as policy,
    ):
        return casbin.Enforcer(str(model), str(policy))


async def employee_of(session: AsyncSession, principal: Principal) -> Employee | None:
    if principal.realm != STAFF_REALM:
        return None
    employee: Employee | None = await session.scalar(
        select(Employee).where(
            Employee.idp_subject == principal.subject, Employee.status == EmployeeStatus.ACTIVE
        )
    )
    return employee


async def staff_account(session: AsyncSession, principal: Principal) -> StaffAccount | None:
    if principal.realm != STAFF_REALM:
        return None
    account: StaffAccount | None = await session.scalar(
        select(StaffAccount).where(StaffAccount.idp_subject == principal.subject)
    )
    return account


async def ancestors(session: AsyncSession, department_id: uuid.UUID) -> list[uuid.UUID]:
    """部门自身及全部上级，从近到远。上级链有环时截断（接口层已禁止成环）。"""
    chain: list[uuid.UUID] = []
    current: uuid.UUID | None = department_id
    while current is not None and current not in chain and len(chain) < 64:
        chain.append(current)
        current = await session.scalar(select(Department.parent_id).where(Department.id == current))
    return chain


async def custom_grants(
    session: AsyncSession,
    principal: Principal,
    account: StaffAccount | None,
    department_id: uuid.UUID | None,
    *,
    ignore_scope: bool = False,
) -> set[str]:
    """账号的自定义角色在该部门上生效的功能点（``perm:obj:act``）。

    ignore_scope=True 时不看数据范围，用于下发菜单（菜单是否显示不随部门变化）。"""
    if account is None:
        return set()
    rows = (
        await session.execute(
            select(StaffRole.data_scope, StaffRolePermission.permission)
            .join(StaffRoleMember, StaffRoleMember.role_id == StaffRole.id)
            .join(StaffRolePermission, StaffRolePermission.role_id == StaffRole.id)
            .where(StaffRoleMember.account_id == account.id)
        )
    ).all()
    grants: set[str] = set()
    scoped: list[tuple[str, str]] = []
    for scope, permission in rows:
        if permission in GLOBAL_ONLY and scope != DataScope.ALL.value:
            continue
        if ignore_scope or scope == DataScope.ALL.value or permission not in DEPARTMENT_DOMAIN:
            grants.add(permission)
        else:
            scoped.append((scope, permission))
    if scoped and department_id is not None:
        employee = await employee_of(session, principal)
        if employee is not None:
            chain: list[uuid.UUID] | None = None
            for scope, permission in scoped:
                if department_id == employee.department_id:
                    grants.add(permission)
                elif scope == DataScope.DEPARTMENT_TREE.value:
                    chain = chain if chain is not None else await ancestors(session, department_id)
                    if employee.department_id in chain:
                        grants.add(permission)
    return {CUSTOM + g for g in grants}


async def descendants(session: AsyncSession, department_id: uuid.UUID) -> set[uuid.UUID]:
    """部门自身及全部下级。"""
    tree = select(Department.id).where(Department.id == department_id).cte("tree", recursive=True)
    tree = tree.union(select(Department.id).where(Department.parent_id == tree.c.id))
    return set((await session.scalars(select(tree.c.id))).all())


async def scoped_departments(
    session: AsyncSession, principal: Principal, permission: str
) -> set[uuid.UUID]:
    """范围窄于「全部」的自定义角色授予该功能点的部门集合（列表类接口用来放宽可见范围）。"""
    account = await staff_account(session, principal)
    if account is None or account.disabled:
        return set()
    scopes = set(
        (
            await session.scalars(
                select(StaffRole.data_scope)
                .join(StaffRoleMember, StaffRoleMember.role_id == StaffRole.id)
                .join(StaffRolePermission, StaffRolePermission.role_id == StaffRole.id)
                .where(
                    StaffRoleMember.account_id == account.id,
                    StaffRolePermission.permission == permission,
                    StaffRole.data_scope != DataScope.ALL.value,
                )
            )
        ).all()
    )
    if not scopes:
        return set()
    employee = await employee_of(session, principal)
    if employee is None:
        return set()
    if DataScope.DEPARTMENT_TREE.value in scopes:
        return await descendants(session, employee.department_id)
    return {employee.department_id}


async def departments_allowing(
    session: AsyncSession,
    enforcer: casbin.Enforcer,
    principal: Principal,
    obj: str,
    act: str,
) -> set[uuid.UUID] | None:
    """该功能点生效的部门：None 表示全局都有；账号停用或一个都没有时为空集。

    列表类接口用它裁剪可见范围。候选部门取本人所在部门、被任命的部门与自定义角色的数据范围，
    逐个用 roles_in 复核，所以停用、数据范围与内置角色的规则都只在 roles_in 一处。"""
    account = await staff_account(session, principal)
    if account is not None and account.disabled:
        return set()
    if allowed(enforcer, await roles_in(session, principal, None), obj, act):
        return None
    candidates: set[uuid.UUID] = set()
    employee = await employee_of(session, principal)
    if employee is not None:
        candidates.add(employee.department_id)
        candidates.update(
            (
                await session.scalars(
                    select(RoleBinding.department_id).where(RoleBinding.employee_id == employee.id)
                )
            ).all()
        )
    candidates |= await scoped_departments(session, principal, f"{obj}:{act}")
    return {
        d for d in candidates if allowed(enforcer, await roles_in(session, principal, d), obj, act)
    }


async def roles_in(
    session: AsyncSession, principal: Principal, department_id: uuid.UUID | None
) -> set[str]:
    account = await staff_account(session, principal)
    if account is not None and account.disabled:
        return set()
    roles = set(principal.platform_roles)
    roles |= await custom_grants(session, principal, account, department_id)
    if department_id is None:
        return roles
    employee = await employee_of(session, principal)
    if employee is None:
        return roles
    if employee.department_id == department_id:
        roles.add("dept_member")
    bound = await session.scalars(
        select(RoleBinding.role).where(
            RoleBinding.employee_id == employee.id, RoleBinding.department_id == department_id
        )
    )
    roles.update(bound)
    return roles


async def member_of(session: AsyncSession, principal: Principal) -> Member | None:
    if principal.realm != CUSTOMER_REALM:
        return None
    member: Member | None = await session.scalar(
        select(Member).where(
            Member.idp_subject == principal.subject, Member.status == MemberStatus.ACTIVE
        )
    )
    return member


async def roles_in_org(
    session: AsyncSession, principal: Principal, customer_org_id: uuid.UUID
) -> set[str]:
    account = await staff_account(session, principal)
    if account is not None and account.disabled:
        return set()
    # 客户组织没有部门维度：自定义角色只取平台级功能点与范围为「全部」的部分
    roles = set(principal.platform_roles)
    roles |= await custom_grants(session, principal, account, None)
    member = await member_of(session, principal)
    if member is not None and member.customer_org_id == customer_org_id:
        roles.add(member.role.value)
    return roles


def allowed(enforcer: casbin.Enforcer, roles: set[str], obj: str, act: str) -> bool:
    if f"{CUSTOM}{obj}:{act}" in roles:
        return True
    return any(enforcer.enforce(role, obj, act) for role in roles if not role.startswith(CUSTOM))


def role_permissions(enforcer: casbin.Enforcer, role: str) -> set[str]:
    """内置角色在 policy.csv 里的功能点（obj:act）。"""
    return {f"{obj}:{act}" for _, obj, act in enforcer.get_permissions_for_user(role)}


async def all_permissions(
    session: AsyncSession, enforcer: casbin.Enforcer, principal: Principal
) -> set[str]:
    """员工侧账号在任一上下文里持有的功能点并集，用于下发菜单与按钮（不作授权依据）。"""
    if principal.realm != STAFF_REALM:
        return set()
    account = await staff_account(session, principal)
    if account is not None and account.disabled:
        return set()
    roles = set(principal.platform_roles)
    employee = await employee_of(session, principal)
    if employee is not None:
        roles.add("dept_member")
        roles.update(
            (
                await session.scalars(
                    select(RoleBinding.role).where(RoleBinding.employee_id == employee.id)
                )
            ).all()
        )
    granted: set[str] = set()
    for role in roles:
        granted |= role_permissions(enforcer, role)
    custom = await custom_grants(session, principal, account, None, ignore_scope=True)
    granted |= {g.removeprefix(CUSTOM) for g in custom}
    return granted
