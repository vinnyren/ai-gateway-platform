"""内控组织管理（ADR-0022）：部门树、员工检索与调动、停用与启用、部门项目与管理员列表。

参考 foundation-platform（MIT）后端的部门、员工管理接口：部门带上级、员工分页检索、
批量调动部门。员工的账号与登录仍在 Keycloak（ADR-0011），门户只维护员工档案。
"""

import uuid
from typing import Annotated, Literal

import casbin
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdminError
from portal_api import audit
from portal_api.api.deps import (
    INTERNAL_CONTROL,
    ActorDep,
    LiteLLMDep,
    PrincipalDep,
    SessionDep,
    require,
)
from portal_api.api.schemas import (
    DepartmentOut,
    EmployeeOut,
    Page,
    ProjectOut,
    ReasonIn,
    RoleBindingOut,
)
from portal_api.auth import Principal
from portal_api.authz import (
    ancestors,
    departments_allowing,
    descendants,
    employee_of,
)
from portal_api.models import (
    ApiToken,
    Department,
    Employee,
    EmployeeStatus,
    Project,
    RoleBinding,
    TokenStatus,
)
from portal_api.offboarding import offboard_employee, revoke_all_tokens
from portal_api.projection import project_department

router = APIRouter(prefix="/api/v1", tags=["organization"], dependencies=INTERNAL_CONTROL)


class DepartmentPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    parent_id: uuid.UUID | None = None
    clear_parent: bool = False  # 设为顶级部门


class EmployeePatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    department_id: uuid.UUID | None = None


class EmployeeRowOut(EmployeeOut):
    directory_source: str | None
    directory_version: int
    department_name: str
    active_tokens: int


def _enforcer(request: Request) -> casbin.Enforcer:
    enforcer: casbin.Enforcer = request.app.state.enforcer
    return enforcer


async def _department(session: AsyncSession, department_id: uuid.UUID) -> Department:
    department = await session.get(Department, department_id)
    if department is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    return department


# ---- 部门 ----


@router.patch("/departments/{department_id}", response_model=DepartmentOut)
async def update_department(
    department_id: uuid.UUID,
    body: DepartmentPatch,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> Department:
    """改名或调整上级。上级不能是自己或自己的下级（不允许成环）。"""
    await require(request, session, principal, None, "department", "update")
    department = await session.get(Department, department_id, with_for_update=True)
    if department is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    before = {"name": department.name, "parent_id": department.parent_id}
    if body.clear_parent:
        department.parent_id = None
    elif body.parent_id is not None and body.parent_id != department.parent_id:
        await _department(session, body.parent_id)
        if department.id in await ancestors(session, body.parent_id):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "parent would form a cycle")
        department.parent_id = body.parent_id
    renamed = body.name is not None and body.name != department.name
    if body.name is not None:
        department.name = body.name
    after = {"name": department.name, "parent_id": department.parent_id}
    if after == before:
        return department
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "already exists") from exc
    await audit.append(
        session,
        actor,
        "department.update",
        "department",
        str(department.id),
        before=before,
        after=after,
    )
    if renamed:  # team 名称跟随部门名称
        try:
            await project_department(litellm, department)
        except LiteLLMAdminError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "gateway update failed") from exc
    await session.commit()
    return department


@router.get("/departments/{department_id}/projects", response_model=list[ProjectOut])
async def list_projects(
    department_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[Project]:
    await _department(session, department_id)
    await require(request, session, principal, department_id, "department", "read")
    rows = await session.scalars(
        select(Project).where(Project.department_id == department_id).order_by(Project.name)
    )
    return list(rows.all())


@router.get("/departments/{department_id}/role-bindings", response_model=list[RoleBindingOut])
async def list_role_bindings(
    department_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[RoleBinding]:
    await _department(session, department_id)
    await require(request, session, principal, department_id, "department", "read")
    rows = await session.scalars(
        select(RoleBinding)
        .where(RoleBinding.department_id == department_id)
        .order_by(RoleBinding.created_at)
    )
    return list(rows.all())


@router.delete(
    "/departments/{department_id}/role-bindings/{binding_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_role_binding(
    department_id: uuid.UUID,
    binding_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Response:
    await require(request, session, principal, department_id, "role_binding", "manage")
    binding = await session.get(RoleBinding, binding_id)
    if binding is None or binding.department_id != department_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "role binding not found")
    me = await employee_of(session, principal)
    if me is not None and binding.employee_id == me.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot change your own roles")
    await audit.append(
        session,
        actor,
        "role_binding.delete",
        "role_binding",
        str(binding.id),
        before={
            "employee_id": binding.employee_id,
            "department_id": department_id,
            "role": binding.role,
        },
    )
    await session.delete(binding)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---- 员工 ----


async def _manageable(
    request: Request, session: AsyncSession, principal: Principal
) -> set[uuid.UUID] | None:
    """可管理员工的部门；None 表示全部。一个都没有时 403（账号停用同样如此）。"""
    visible = await departments_allowing(
        session, _enforcer(request), principal, "employee", "manage"
    )
    if visible is not None and not visible:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "forbidden")
    return visible


@router.get("/employees", response_model=Page[EmployeeRowOut])
async def search_employees(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    department_id: uuid.UUID | None = None,
    include_sub: bool = True,
    status_: Annotated[EmployeeStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 20,
) -> Page[EmployeeRowOut]:
    """员工分页检索（参考 foundation-platform 的员工查询：按部门含下级、关键字、状态）。"""
    scope = await _manageable(request, session, principal)
    query = select(Employee, Department.name).join(
        Department, Department.id == Employee.department_id
    )
    if scope is not None:
        query = query.where(Employee.department_id.in_(scope))
    if department_id is not None:
        wanted = await descendants(session, department_id) if include_sub else {department_id}
        query = query.where(Employee.department_id.in_(wanted))
    if q:
        like = f"%{q}%"
        query = query.where(
            or_(Employee.display_name.ilike(like), Employee.idp_subject.ilike(like))
        )
    if status_ is not None:
        query = query.where(Employee.status == status_)
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (
        await session.execute(
            query.order_by(Employee.display_name, Employee.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    ids = [e.id for e, _ in rows]
    tokens = dict(
        (
            await session.execute(
                select(ApiToken.employee_id, func.count())
                .where(
                    ApiToken.employee_id.in_(ids),
                    ApiToken.status.in_([TokenStatus.ACTIVE, TokenStatus.PENDING]),
                )
                .group_by(ApiToken.employee_id)
            )
        ).all()
    )
    return Page[EmployeeRowOut](
        items=[
            EmployeeRowOut(
                **EmployeeOut.model_validate(e).model_dump(),
                department_name=name,
                directory_version=e.directory_version,
                directory_source=e.directory_source,
                active_tokens=tokens.get(e.id, 0),
            )
            for e, name in rows
        ],
        total=total,
    )


async def _locked_employee(session: AsyncSession, employee_id: uuid.UUID) -> Employee:
    employee = await session.get(
        Employee, employee_id, with_for_update=True, populate_existing=True
    )
    if employee is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "employee not found")
    return employee


def _state(employee: Employee) -> dict[str, object]:
    return {
        "display_name": employee.display_name,
        "department_id": employee.department_id,
        "status": employee.status.value,
    }


@router.patch("/employees/{employee_id}", response_model=EmployeeOut)
async def update_employee(
    employee_id: uuid.UUID,
    body: EmployeePatch,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Employee:
    """改名或调动部门。调动须同时有原部门与新部门的员工管理权限；有效令牌须先吊销。"""
    employee = await _locked_employee(session, employee_id)
    await require(request, session, principal, employee.department_id, "employee", "manage")
    before = _state(employee)
    revoked: list[str] = []
    if body.department_id is not None and body.department_id != employee.department_id:
        await _department(session, body.department_id)
        await require(request, session, principal, body.department_id, "employee", "manage")
        active = await session.scalar(
            select(func.count())
            .select_from(ApiToken)
            .where(
                ApiToken.employee_id == employee.id,
                ApiToken.status.in_([TokenStatus.ACTIVE, TokenStatus.PENDING]),
            )
        )
        if active:
            # 令牌的成本归集到签发时的部门，调动前先吊销，避免新部门的人用旧部门预算
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"revoke the employee's {active} active tokens first"
            )
        removed = await session.scalars(
            delete(RoleBinding)
            .where(RoleBinding.employee_id == employee.id)
            .returning(RoleBinding.department_id)
        )
        revoked = sorted(str(d) for d in removed)
        employee.department_id = body.department_id
    if body.display_name is not None:
        employee.display_name = body.display_name
    after = _state(employee)
    if revoked:
        after = {**after, "removed_admin_departments": revoked}
    if after != before:
        await audit.append(
            session,
            actor,
            "employee.update",
            "employee",
            str(employee.id),
            before=before,
            after=after,
        )
        await session.commit()
    return employee


@router.post("/employees/{employee_id}/disable", response_model=EmployeeOut)
async def disable_employee(
    employee_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> Employee:
    """手工停用员工：与离职断权相同，先吊销全部令牌（含签发中的）再停用。"""
    employee = await _locked_employee(session, employee_id)
    await require(request, session, principal, employee.department_id, "employee", "manage")
    me = await employee_of(session, principal)
    if me is not None and me.id == employee.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot disable yourself")
    if employee.status != EmployeeStatus.ACTIVE:
        return employee
    before = _state(employee)
    try:
        tokens = await revoke_all_tokens(
            session,
            litellm,
            actor,
            ApiToken.employee_id == employee.id,
            note=body.reason,
            settings=request.app.state.settings,
        )
    except LiteLLMAdminError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "gateway update failed") from exc
    employee.status = EmployeeStatus.DISABLED
    await audit.append(
        session,
        actor,
        "employee.disable",
        "employee",
        str(employee.id),
        before=before,
        after=_state(employee),
        note=f"{body.reason}; tokens revoked: {len(tokens)}",
    )
    await session.commit()
    return employee


@router.post("/employees/{employee_id}/enable", response_model=EmployeeOut)
async def enable_employee(
    employee_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Employee:
    """重新开通（离职断权后在 Keycloak 重新启用的员工不会自动恢复，由此处人工开通）。"""
    employee = await _locked_employee(session, employee_id)
    await require(request, session, principal, employee.department_id, "employee", "manage")
    if employee.status == EmployeeStatus.ACTIVE:
        return employee
    before = _state(employee)
    employee.status = EmployeeStatus.ACTIVE
    await audit.append(
        session,
        actor,
        "employee.enable",
        "employee",
        str(employee.id),
        before=before,
        after=_state(employee),
        note=body.reason,
    )
    await session.commit()
    return employee


DIRECTORY_ID = r"^[A-Za-z0-9_@-][A-Za-z0-9_.@-]{0,254}$"


class DirectoryChange(BaseModel):
    directory_id: str | None = Field(default=None, pattern=DIRECTORY_ID)
    source: Literal["SCIM", "LDAP"]
    externalId: str = Field(min_length=1, max_length=255, pattern=r"^\S+$")
    displayName: str = Field(min_length=1, max_length=100, pattern=r"\S")
    active: bool
    department_id: uuid.UUID
    version: int = Field(gt=0, le=9007199254740991)
    expected: str | None = None


class DirectoryImpact(BaseModel):
    action: str
    revoked: int
    removed_roles: int
    stamp: str


@router.post("/employees/directory/sync")
async def apply_directory_change(
    body: DirectoryChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> DirectoryImpact:
    """按目录变更序号逐人同步。调动与离职断开原部门授权。预览过期时须重新核对。"""
    import hashlib

    await require(request, session, principal, None, "staff_account", "manage")
    if body.directory_id:
        current = await _read_directory(body.source, body.directory_id, request, session, actor)
        if (
            current.subject != body.externalId
            or current.active != body.active
            or current.display_name != body.displayName
            or (current.version is not None and current.version != body.version)
        ):
            raise HTTPException(409, "目录已变化，请重新读取并预览")
    if body.externalId == principal.subject:
        raise HTTPException(409, "无法变更本人账号")
    await _department(session, body.department_id)
    await require(request, session, principal, body.department_id, "employee", "manage")
    e = await session.scalar(
        select(Employee)
        .where(Employee.idp_subject == body.externalId)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    before = _state(e) if e else None
    if e:
        await require(request, session, principal, e.department_id, "employee", "manage")
        if e.directory_source and e.directory_source != body.source:
            raise HTTPException(409, "目录来源与首次登记不符")
        if body.version <= e.directory_version:
            raise HTTPException(409, "目录序号已处理或已过期")
        if body.active and e.status != EmployeeStatus.ACTIVE:
            raise HTTPException(409, "请先单独复核员工和账号启用申请")
        if not body.active and e.department_id != body.department_id:
            raise HTTPException(409, "离职记录必须匹配原部门")
    elif not body.active:
        raise HTTPException(409, "未找到离职员工")
    moved = bool(e and e.department_id != body.department_id)
    action = "离职停用" if not body.active else "新建" if not e else "调岗" if moved else "更新"
    ids: list[uuid.UUID] = []
    roles: list[uuid.UUID] = []
    if e and (moved or not body.active):
        ids = list(
            await session.scalars(
                select(ApiToken.id)
                .where(
                    ApiToken.employee_id == e.id,
                    ApiToken.status.in_([TokenStatus.ACTIVE, TokenStatus.PENDING]),
                )
                .order_by(ApiToken.id)
                .with_for_update()
            )
        )
        bindings = (
            await session.scalars(
                select(RoleBinding)
                .where(RoleBinding.employee_id == e.id)
                .order_by(RoleBinding.id)
                .with_for_update()
            )
        ).all()
        for binding in bindings:
            await require(request, session, principal, binding.department_id, "employee", "manage")
            roles.append(binding.id)
    stamp = hashlib.sha256(
        str(
            (
                body.model_dump(exclude={"expected"}),
                before,
                (e.id, e.directory_version) if e else None,
                ids,
                roles,
            )
        ).encode()
    ).hexdigest()
    impact = DirectoryImpact(action=action, revoked=len(ids), removed_roles=len(roles), stamp=stamp)
    if body.expected is None:
        return impact
    if stamp != body.expected:
        raise HTTPException(409, "影响范围已变化，请重新预览")
    if e is None:
        e = Employee(
            department_id=body.department_id,
            idp_subject=body.externalId,
            display_name=body.displayName.strip(),
        )
        session.add(e)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise HTTPException(409, "员工已登记，请重新预览") from exc
    try:
        if not body.active:
            await offboard_employee(session, litellm, e.id, "directory", request.app.state.settings)
        elif moved:
            await revoke_all_tokens(
                session,
                litellm,
                actor,
                ApiToken.employee_id == e.id,
                settings=request.app.state.settings,
                note="目录调岗",
            )
    except LiteLLMAdminError as exc:
        raise HTTPException(502, "网关暂未完成吊销，请重新预览后重试") from exc
    if roles:
        await session.execute(delete(RoleBinding).where(RoleBinding.id.in_(roles)))
    e.display_name = body.displayName.strip()
    e.department_id = body.department_id
    e.directory_source = body.source
    e.directory_version = body.version
    await audit.append(
        session,
        actor,
        "employee.directory_sync",
        "employee",
        str(e.id),
        before=before,
        after={
            **_state(e),
            "source": body.source,
            "directory_id": body.directory_id,
            "verified": bool(body.directory_id and request.app.state.settings.env != "e2e"),
            "version": body.version,
            "removed_roles": roles,
            "revoked": ids,
        },
    )
    await session.commit()
    return impact


class DirectoryRecord(BaseModel):
    subject: str = Field(min_length=1, max_length=255, pattern=r"^\S+$")
    display_name: str = Field(min_length=1, max_length=100)
    active: bool
    version: int | None = None
    simulated: bool = False


@router.get("/employees/directory/record")
async def directory_record(
    source: Literal["SCIM", "LDAP"],
    subject: Annotated[str, Query(pattern=DIRECTORY_ID)],
    session: SessionDep,
    request: Request,
    principal: PrincipalDep,
    actor: ActorDep,
) -> DirectoryRecord:
    await require(request, session, principal, None, "staff_account", "manage")
    result = await _read_directory(source, subject, request, session, actor)
    await audit.append(
        session,
        actor,
        "employee.directory_read",
        "directory",
        result.subject,
        after={"source": source, "simulated": result.simulated},
    )
    await session.commit()
    return result


async def _read_directory(
    source: Literal["SCIM", "LDAP"],
    subject: str,
    request: Request,
    session: SessionDep,
    actor: ActorDep,
) -> DirectoryRecord:
    import ssl

    import httpx

    from portal_api.offboarding import DirectoryError, KeycloakDirectory

    cfg = request.app.state.settings
    if cfg.env == "e2e":
        result = DirectoryRecord(
            subject=subject, display_name="演示目录成员", active=True, version=1, simulated=True
        )
    else:
        try:
            if source == "SCIM":
                if not cfg.scim_url.startswith("https://") or not cfg.scim_token.get_secret_value():
                    raise HTTPException(409, "请先为部署配置受信任的 SCIM 服务")
                tls = ssl.create_default_context(cafile=cfg.scim_ca_file or None)
                async with httpx.AsyncClient(timeout=5, trust_env=False, verify=tls) as client:
                    r = await client.get(
                        cfg.scim_url.rstrip("/") + "/Users/" + subject,
                        headers={
                            "Authorization": "Bearer " + cfg.scim_token.get_secret_value(),
                            "Accept": "application/scim+json",
                        },
                    )
                    r.raise_for_status()
                    result = parse_scim(r.json(), subject)
            else:
                if not cfg.idp_sync_client_secret.get_secret_value():
                    raise HTTPException(409, "请先在员工身份源配置 LDAP 联邦及只读目录服务")
                directory = KeycloakDirectory.create(
                    cfg.idp_admin_url,
                    cfg.idp_realm,
                    cfg.idp_sync_client_id,
                    cfg.idp_sync_client_secret.get_secret_value(),
                )
                try:
                    user = await directory.employee(subject)
                finally:
                    await directory.aclose()
                result = DirectoryRecord(
                    subject=subject, display_name=user["username"], active=user["enabled"]
                )
        except (DirectoryError, KeyError, ValueError, TypeError, OSError, httpx.HTTPError) as exc:
            await audit.append(
                session,
                actor,
                "employee.directory_read_failed",
                "directory",
                subject,
                after={"source": source, "cause": type(exc).__name__},
            )
            await session.commit()
            raise HTTPException(
                502, "读取失败或身份状态不完整，请核实目录绑定，未更改账号"
            ) from exc
    return result


def parse_scim(data: object, user_id: str) -> DirectoryRecord:
    from datetime import datetime

    if (
        not isinstance(data, dict)
        or data.get("id") != user_id
        or type(data.get("active")) is not bool
    ):
        raise ValueError("不明确的目录状态")
    raw = data["meta"]["lastModified"]
    stamp = datetime.fromisoformat(raw)
    if not stamp.tzinfo:
        raise ValueError("时间缺少时区")
    return DirectoryRecord(
        subject=data["externalId"],
        display_name=data["displayName"],
        active=data["active"],
        version=int(stamp.timestamp() * 1000),
    )
