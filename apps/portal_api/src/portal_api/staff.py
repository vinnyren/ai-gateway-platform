"""员工账号与自定义角色（ADR-0022）。

参考 foundation-platform（MIT）后端 ``module/system`` 的员工—角色—菜单—数据范围：角色由一组
功能点组成、授予员工账号、带数据范围。本模块是它的 Python 改写，另加防提权规则：

- 不能修改自己的角色成员，也不能停用自己
- 授予、撤销、编辑、删除一个自定义角色，操作者须在全局持有该角色的全部功能点
  （内置角色的功能点视为全局；自定义角色只有范围为「全部」或平台级功能点计入）
- 只能勾选可授予的功能点（角色管理、账号停用不可授予）
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

import casbin
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import audit
from portal_api.auth import STAFF_REALM, Principal
from portal_api.authz import CUSTOM, custom_grants, role_permissions, staff_account
from portal_api.console_menu import DEPARTMENT_DOMAIN, GLOBAL_ONLY, GRANTABLE
from portal_api.models import (
    DataScope,
    StaffAccount,
    StaffRole,
    StaffRoleMember,
    StaffRolePermission,
)

CODE = re.compile(r"^[a-z][a-z0-9_]{1,49}$")
RESERVED = frozenset(
    {
        "platform_admin",
        "finance",
        "operations",
        "auditor",
        "compliance",
        "dept_admin",
        "dept_member",
        "org_admin",
        "org_member",
    }
)


class StaffError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _forbidden(detail: str) -> StaffError:
    return StaffError(403, detail)


# ---- 账号 ----


async def register_login(session: AsyncSession, principal: Principal) -> StaffAccount | None:
    """员工侧主体调用 /me 时登记账号、刷新最近登录时间与 IdP 角色。调用方提交事务。"""
    if principal.realm != STAFF_REALM:
        return None
    now = datetime.now(UTC)
    stmt = (
        insert(StaffAccount)
        .values(
            id=uuid.uuid4(),
            idp_subject=principal.subject,
            username=principal.name,
            idp_roles=sorted(principal.platform_roles),
            last_login_at=now,
        )
        .on_conflict_do_update(
            index_elements=[StaffAccount.idp_subject],
            set_={
                "username": principal.name,
                "idp_roles": sorted(principal.platform_roles),
                "last_login_at": now,
            },
        )
        .returning(StaffAccount.id)
    )
    account_id = (await session.execute(stmt)).scalar_one()
    return await session.get(StaffAccount, account_id, populate_existing=True)


async def global_permissions(
    session: AsyncSession, enforcer: casbin.Enforcer, principal: Principal
) -> set[str]:
    """操作者在全局（不受部门范围限制）持有的功能点：内置角色 ∪ 全局生效的自定义角色。"""
    account = await staff_account(session, principal)
    if account is not None and account.disabled:
        return set()
    granted: set[str] = set()
    for role in principal.platform_roles:
        granted |= role_permissions(enforcer, role)
    custom = await custom_grants(session, principal, account, None)
    return granted | {g.removeprefix(CUSTOM) for g in custom}


async def set_disabled(
    session: AsyncSession,
    actor: audit.Actor,
    me: StaffAccount | None,
    account: StaffAccount,
    *,
    disabled: bool,
    reason: str,
) -> StaffAccount:
    if me is not None and me.id == account.id:
        raise _forbidden("cannot change your own account")
    if account.disabled == disabled:
        return account
    before = {"disabled": account.disabled}
    account.disabled = disabled
    await audit.append(
        session,
        actor,
        "staff_account.disable" if disabled else "staff_account.enable",
        "staff_account",
        str(account.id),
        before=before,
        after={"disabled": disabled},
        note=reason,
    )
    return account


# ---- 自定义角色 ----


def _check_scope(scope: str, permissions: Iterable[str]) -> None:
    grants = set(permissions)
    if scope != DataScope.ALL.value and GLOBAL_ONLY.intersection(grants):
        raise StaffError(422, "全局功能只可授予数据范围为全部的角色")
    if "governance:manage" in grants and "governance:read" not in grants:
        raise StaffError(422, "复核治理凭证需要同时授予查看权限")


def _check_permissions(permissions: Iterable[str]) -> list[str]:
    wanted = sorted(set(permissions))
    unknown = [p for p in wanted if p not in GRANTABLE]
    if unknown:
        raise StaffError(422, f"not grantable: {', '.join(unknown)}")
    return wanted


async def role_permission_set(session: AsyncSession, role: StaffRole) -> set[str]:
    rows = await session.scalars(
        select(StaffRolePermission.permission).where(StaffRolePermission.role_id == role.id)
    )
    return set(rows.all())


def _require_holds(held: set[str], needed: Iterable[str]) -> None:
    missing = sorted(set(needed) - held)
    if missing:
        raise _forbidden(f"you do not hold: {', '.join(missing)}")


def _snapshot(role: StaffRole, permissions: Iterable[str]) -> dict[str, object]:
    return {
        "code": role.code,
        "name": role.name,
        "remark": role.remark,
        "data_scope": role.data_scope,
        "permissions": sorted(permissions),
    }


async def create_role(
    session: AsyncSession,
    actor: audit.Actor,
    held: set[str],
    *,
    code: str,
    name: str,
    remark: str | None,
    data_scope: DataScope,
    permissions: Iterable[str],
) -> StaffRole:
    if not CODE.match(code) or code in RESERVED:
        raise StaffError(422, "code must match [a-z][a-z0-9_]{1,49} and not be a built-in role")
    wanted = _check_permissions(permissions)
    _check_scope(data_scope.value, wanted)
    _require_holds(held, wanted)
    exists = await session.scalar(
        select(func.count())
        .select_from(StaffRole)
        .where(or_(StaffRole.code == code, StaffRole.name == name))
    )
    if exists:
        raise StaffError(409, "role code or name already exists")
    role = StaffRole(
        id=uuid.uuid4(), code=code, name=name, remark=remark, data_scope=data_scope.value
    )
    session.add(role)
    await session.flush()
    session.add_all(StaffRolePermission(role_id=role.id, permission=p) for p in wanted)
    await audit.append(
        session,
        actor,
        "staff_role.create",
        "staff_role",
        str(role.id),
        after=_snapshot(role, wanted),
    )
    return role


async def update_role(
    session: AsyncSession,
    actor: audit.Actor,
    held: set[str],
    role: StaffRole,
    *,
    name: str | None = None,
    remark: str | None = None,
    data_scope: DataScope | None = None,
    permissions: Iterable[str] | None = None,
) -> StaffRole:
    current = await role_permission_set(session, role)
    _require_holds(held, current)
    before = _snapshot(role, current)
    wanted = current if permissions is None else set(_check_permissions(permissions))
    _check_scope(data_scope.value if data_scope else role.data_scope, wanted)
    _require_holds(held, wanted)
    if name is not None and name != role.name:
        taken = await session.scalar(
            select(func.count())
            .select_from(StaffRole)
            .where(StaffRole.name == name, StaffRole.id != role.id)
        )
        if taken:
            raise StaffError(409, "role name already exists")
        role.name = name
    if remark is not None:
        role.remark = remark or None
    if data_scope is not None:
        role.data_scope = data_scope.value
    if wanted != current:
        await session.execute(
            delete(StaffRolePermission).where(StaffRolePermission.role_id == role.id)
        )
        session.add_all(StaffRolePermission(role_id=role.id, permission=p) for p in wanted)
    role.updated_at = datetime.now(UTC)
    after = _snapshot(role, wanted)
    if after != before:
        await audit.append(
            session,
            actor,
            "staff_role.update",
            "staff_role",
            str(role.id),
            before=before,
            after=after,
        )
    return role


async def delete_role(
    session: AsyncSession, actor: audit.Actor, held: set[str], role: StaffRole
) -> None:
    current = await role_permission_set(session, role)
    _require_holds(held, current)
    members = (
        await session.scalars(
            select(StaffRoleMember.account_id).where(StaffRoleMember.role_id == role.id)
        )
    ).all()
    await audit.append(
        session,
        actor,
        "staff_role.delete",
        "staff_role",
        str(role.id),
        before=_snapshot(role, current) | {"members": sorted(str(m) for m in members)},
    )
    await session.delete(role)


async def change_members(
    session: AsyncSession,
    actor: audit.Actor,
    held: set[str],
    me: StaffAccount | None,
    role: StaffRole,
    account_ids: Iterable[uuid.UUID],
    *,
    grant: bool,
) -> list[uuid.UUID]:
    """授予或撤销角色成员，返回实际变化的账号。"""
    ids = sorted(set(account_ids))
    if me is not None and me.id in ids:
        raise _forbidden("cannot change your own roles")
    _require_holds(held, await role_permission_set(session, role))
    found = set(
        (await session.scalars(select(StaffAccount.id).where(StaffAccount.id.in_(ids)))).all()
    )
    missing = [str(i) for i in ids if i not in found]
    if missing:
        raise StaffError(404, f"account not found: {', '.join(missing)}")
    existing = set(
        (
            await session.scalars(
                select(StaffRoleMember.account_id).where(
                    StaffRoleMember.role_id == role.id, StaffRoleMember.account_id.in_(ids)
                )
            )
        ).all()
    )
    if grant:
        changed = [i for i in ids if i not in existing]
        session.add_all(
            StaffRoleMember(role_id=role.id, account_id=i, granted_by=actor.subject)
            for i in changed
        )
    else:
        changed = [i for i in ids if i in existing]
        if changed:
            await session.execute(
                delete(StaffRoleMember).where(
                    StaffRoleMember.role_id == role.id, StaffRoleMember.account_id.in_(changed)
                )
            )
    for account_id in changed:
        await audit.append(
            session,
            actor,
            "staff_role.grant" if grant else "staff_role.revoke",
            "staff_account",
            str(account_id),
            after={"role": role.code},
        )
    return changed


def scope_note(role: StaffRole, permissions: Iterable[str]) -> list[str]:
    """数据范围只约束部门域功能点：列出受范围约束的那些，供页面提示。"""
    if role.data_scope == DataScope.ALL.value:
        return []
    return sorted(p for p in permissions if p in DEPARTMENT_DOMAIN)
