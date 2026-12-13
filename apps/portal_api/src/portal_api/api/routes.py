"""内控侧门户 API（P1 增量 1）。每个写操作与其审计记录在同一事务内提交。"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from gw_contracts.litellm_admin import LiteLLMAdminError
from portal_api import audit
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.api.schemas import (
    ChainReportOut,
    DepartmentIn,
    DepartmentOut,
    EmployeeIn,
    EmployeeOut,
    IssuedTokenOut,
    MeOut,
    ProjectIn,
    ProjectOut,
    RoleBindingIn,
    RoleBindingOut,
    TokenIn,
    TokenOut,
)
from portal_api.authz import employee_of
from portal_api.models import (
    ApiToken,
    Department,
    Employee,
    EmployeeStatus,
    Project,
    RoleBinding,
    TokenStatus,
)
from portal_api.projection import issue_key, project_department, team_id_for, token_snapshot

router = APIRouter(prefix="/api/v1")


def _upstream_error(exc: LiteLLMAdminError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, f"gateway projection failed ({exc.status})")


def _conflict() -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, "already exists")


async def _lock_token(session: SessionDep, token_id: uuid.UUID) -> ApiToken:
    token = await session.get(ApiToken, token_id, with_for_update=True, populate_existing=True)
    if token is None:  # 令牌行不会被删除
        raise HTTPException(status.HTTP_404_NOT_FOUND, "token not found")
    return token


async def _department(session: SessionDep, department_id: uuid.UUID) -> Department:
    department = await session.get(Department, department_id)
    if department is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    return department


@router.get("/me", response_model=MeOut)
async def me(session: SessionDep, principal: PrincipalDep) -> MeOut:
    employee = await employee_of(session, principal)
    return MeOut(
        subject=principal.subject,
        realm=principal.realm,
        platform_roles=sorted(principal.platform_roles),
        employee=EmployeeOut.model_validate(employee) if employee else None,
    )


# ---- 部门 ----


@router.post("/departments", response_model=DepartmentOut, status_code=status.HTTP_201_CREATED)
async def create_department(
    body: DepartmentIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> Department:
    await require(request, session, principal, None, "department", "create")
    department = Department(id=uuid.uuid4(), name=body.name)
    department.litellm_team_id = team_id_for(department.id)
    session.add(department)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise _conflict() from exc
    await audit.append(
        session,
        actor,
        "department.create",
        "department",
        str(department.id),
        after={"name": department.name, "litellm_team_id": department.litellm_team_id},
    )
    # 先投影再提交：投影失败则整体回滚；提交失败只会留下一个可重放覆盖的空 team
    try:
        await project_department(litellm, department)
    except LiteLLMAdminError as exc:
        raise _upstream_error(exc) from exc
    await session.commit()
    return department


@router.get("/departments", response_model=list[DepartmentOut])
async def list_departments(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[Department]:
    if principal.platform_roles:
        await require(request, session, principal, None, "department", "read")
        return list((await session.scalars(select(Department).order_by(Department.name))).all())
    employee = await employee_of(session, principal)
    if employee is None:
        return []
    visible = {employee.department_id}
    visible.update(
        (
            await session.scalars(
                select(RoleBinding.department_id).where(RoleBinding.employee_id == employee.id)
            )
        ).all()
    )
    rows = await session.scalars(
        select(Department).where(Department.id.in_(visible)).order_by(Department.name)
    )
    return list(rows.all())


# ---- 员工 ----


@router.post(
    "/departments/{department_id}/employees",
    response_model=EmployeeOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_employee(
    department_id: uuid.UUID,
    body: EmployeeIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Employee:
    await _department(session, department_id)
    await require(request, session, principal, department_id, "employee", "manage")
    employee = Employee(
        department_id=department_id, idp_subject=body.idp_subject, display_name=body.display_name
    )
    session.add(employee)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise _conflict() from exc
    await audit.append(
        session,
        actor,
        "employee.create",
        "employee",
        str(employee.id),
        after=body.model_dump() | {"department_id": department_id},
    )
    await session.commit()
    return employee


@router.get("/departments/{department_id}/employees", response_model=list[EmployeeOut])
async def list_employees(
    department_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[Employee]:
    await require(request, session, principal, department_id, "employee", "manage")
    rows = await session.scalars(
        select(Employee)
        .where(Employee.department_id == department_id)
        .order_by(Employee.display_name)
    )
    return list(rows.all())


# ---- 项目 ----


@router.post(
    "/departments/{department_id}/projects",
    response_model=ProjectOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    department_id: uuid.UUID,
    body: ProjectIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Project:
    await _department(session, department_id)
    await require(request, session, principal, department_id, "project", "manage")
    project = Project(department_id=department_id, name=body.name)
    session.add(project)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise _conflict() from exc
    await audit.append(
        session,
        actor,
        "project.create",
        "project",
        str(project.id),
        after={"department_id": department_id, "name": body.name},
    )
    await session.commit()
    return project


# ---- 角色绑定 ----


@router.post(
    "/departments/{department_id}/role-bindings",
    response_model=RoleBindingOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_role_binding(
    department_id: uuid.UUID,
    body: RoleBindingIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> RoleBinding:
    await _department(session, department_id)
    await require(request, session, principal, department_id, "role_binding", "manage")
    if await session.get(Employee, body.employee_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "employee not found")
    binding = RoleBinding(employee_id=body.employee_id, department_id=department_id, role=body.role)
    session.add(binding)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise _conflict() from exc
    await audit.append(
        session,
        actor,
        "role_binding.create",
        "role_binding",
        str(binding.id),
        after=body.model_dump() | {"department_id": department_id},
    )
    await session.commit()
    return binding


# ---- 令牌 ----


@router.post(
    "/departments/{department_id}/tokens",
    response_model=IssuedTokenOut,
    status_code=status.HTTP_201_CREATED,
)
async def issue_token(
    department_id: uuid.UUID,
    body: TokenIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> IssuedTokenOut:
    await _department(session, department_id)
    me = await employee_of(session, principal)
    for_self = body.employee_id is None or (me is not None and body.employee_id == me.id)
    if for_self:
        await require(request, session, principal, department_id, "token", "issue_own")
        if me is None or me.department_id != department_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of this department")
        holder = me
    else:
        await require(request, session, principal, department_id, "token", "manage")
        holder_or_none = await session.get(Employee, body.employee_id)
        if (
            holder_or_none is None
            or holder_or_none.department_id != department_id
            or holder_or_none.status != EmployeeStatus.ACTIVE  # 已离职的员工不能再持有令牌
        ):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "employee not found in department")
        holder = holder_or_none
    if body.project_id is not None:
        project = await session.get(Project, body.project_id)
        if project is None or project.department_id != department_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found in department")

    # 第 1 步：落库 pending 并提交，使中途失败可被对账任务发现
    token = ApiToken(
        id=uuid.uuid4(),
        department_id=department_id,
        employee_id=holder.id,
        project_id=body.project_id,
        alias=body.alias,
        models=body.models,
        status=TokenStatus.PENDING,
    )
    session.add(token)
    await session.commit()

    # 第 2 步：在 LiteLLM 签发（不持锁，避免长事务）
    try:
        issued = await issue_key(litellm, token)
    except LiteLLMAdminError as exc:
        # 失败不代表 LiteLLM 没建出 key（如超时）。先按 alias 清理可能的残留，
        # 清理成功才标记 failed；清理也失败则保持 pending，交给对账任务收尾
        try:
            orphan = await litellm.find_key_hash(str(token.id))
            if orphan:
                await litellm.delete_keys([orphan])
        except LiteLLMAdminError:
            raise _upstream_error(exc) from exc
        locked = await _lock_token(session, token.id)
        if locked.status == TokenStatus.PENDING:
            locked.status = TokenStatus.FAILED
            await audit.append(
                session,
                actor,
                "token.issue_failed",
                "api_token",
                str(locked.id),
                after=token_snapshot(locked),
                note=f"litellm {exc.status}" + ("; orphan key deleted" if orphan else ""),
            )
        await session.commit()
        raise _upstream_error(exc) from exc

    # 第 3 步：加锁复查后回写。签发期间令牌可能已被吊销或被对账收尾，
    # 此时不得激活，必须删掉刚签发的 key
    locked = await _lock_token(session, token.id)
    if locked.status != TokenStatus.PENDING:
        final_status = locked.status
        await session.rollback()
        try:
            await litellm.delete_keys([issued.key_hash])
        except LiteLLMAdminError as exc:
            raise _upstream_error(exc) from exc
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"token became {final_status} during issuance"
        )
    locked.status = TokenStatus.ACTIVE
    locked.litellm_key_hash = issued.key_hash
    await audit.append(
        session, actor, "token.issue", "api_token", str(locked.id), after=token_snapshot(locked)
    )
    await session.commit()
    return IssuedTokenOut(**TokenOut.model_validate(locked).model_dump(), key=issued.plaintext)


@router.get("/departments/{department_id}/tokens", response_model=list[TokenOut])
async def list_tokens(
    department_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ApiToken]:
    await _department(session, department_id)
    roles = await require(request, session, principal, department_id, "department", "read")
    query = select(ApiToken).where(ApiToken.department_id == department_id)
    if not (roles & {"platform_admin", "dept_admin", "auditor"}):
        me = await employee_of(session, principal)
        query = query.where(ApiToken.employee_id == (me.id if me else None))
    return list((await session.scalars(query.order_by(ApiToken.created_at))).all())


@router.post("/tokens/{token_id}/revoke", response_model=TokenOut)
async def revoke_token(
    token_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> ApiToken:
    token = await _lock_token(session, token_id)
    me = await employee_of(session, principal)
    if me is not None and token.employee_id == me.id:
        await require(request, session, principal, token.department_id, "token", "revoke_own")
    else:
        await require(request, session, principal, token.department_id, "token", "manage")
    if token.status == TokenStatus.REVOKED:
        return token
    before = token_snapshot(token)
    # 先在网关侧失效，再改门户状态：LiteLLM 失败时门户不显示「已吊销」
    if token.litellm_key_hash:
        try:
            await litellm.delete_keys([token.litellm_key_hash])
        except LiteLLMAdminError as exc:
            raise _upstream_error(exc) from exc
    token.status = TokenStatus.REVOKED
    token.revoked_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "token.revoke",
        "api_token",
        str(token.id),
        before=before,
        after=token_snapshot(token),
    )
    await session.commit()
    return token


# ---- 审计 ----


@router.get("/audit/verify", response_model=ChainReportOut)
async def verify_audit_chain(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> ChainReportOut:
    await require(request, session, principal, None, "audit", "read")
    report = await audit.verify_chain(session)
    return ChainReportOut(
        ok=report.ok,
        checked=report.checked,
        first_bad_id=report.first_bad_id,
        tail_hash=report.tail_hash,
    )
