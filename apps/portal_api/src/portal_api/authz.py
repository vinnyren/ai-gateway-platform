"""权限：Casbin 负责「角色 → 权限」，门户负责「主体在某部门内有哪些角色」。

角色来源：
- 平台级（platform_admin、finance、operations、auditor、compliance）：来自 staff realm 令牌，
  对所有部门与客户组织生效
- 部门域内：员工所属部门自动获得 dept_member；dept_admin 来自 role_binding 表
- 客户组织域内：成员表里的角色（org_admin / org_member），只认 customer realm 的主体

策略文件 policy/policy.csv 随代码评审，任何权限变化都留在 Git 历史中。
"""

import uuid
from importlib import resources

import casbin
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.auth import CUSTOMER_REALM, STAFF_REALM, Principal
from portal_api.models import Employee, EmployeeStatus, Member, MemberStatus, RoleBinding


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


async def roles_in(
    session: AsyncSession, principal: Principal, department_id: uuid.UUID | None
) -> set[str]:
    roles = set(principal.platform_roles)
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
    roles = set(principal.platform_roles)
    member = await member_of(session, principal)
    if member is not None and member.customer_org_id == customer_org_id:
        roles.add(member.role.value)
    return roles


def allowed(enforcer: casbin.Enforcer, roles: set[str], obj: str, act: str) -> bool:
    return any(enforcer.enforce(role, obj, act) for role in roles)
