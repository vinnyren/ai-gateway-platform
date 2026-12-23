"""内控侧门户 API（P1 增量 1）。每个写操作与其审计记录在同一事务内提交。"""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from gw_contracts.litellm_admin import LiteLLMAdminError
from gw_domain.catalog import ChannelRuleError, check_token_models
from portal_api import audit, notifications, staff, team_alerts, token_issue
from portal_api.api import identity_routes, session_routes
from portal_api.api.deps import (
    INTERNAL_CONTROL,
    ActorDep,
    LiteLLMDep,
    PrincipalDep,
    SessionDep,
    require,
    require_org,
)
from portal_api.api.schemas import (
    ApplicationIn,
    ApplicationOut,
    DepartmentIn,
    DepartmentOut,
    DepartmentWorkspace,
    EmployeeIn,
    EmployeeOut,
    IssuedTokenOut,
    MemberOut,
    MeOut,
    ProjectIn,
    ProjectOut,
    RoleBindingIn,
    RoleBindingOut,
    TokenCidrsIn,
    TokenIn,
    TokenOut,
)
from portal_api.authz import (
    CUSTOM,
    all_permissions,
    allowed,
    departments_allowing,
    employee_of,
    member_of,
    role_permissions,
)
from portal_api.console_menu import INTERNAL_POINTS
from portal_api.issue_policy import check_issue_policy
from portal_api.models import (
    ApiToken,
    Department,
    Employee,
    EmployeeStatus,
    Project,
    ProjectApplication,
    RoleBinding,
    TokenStatus,
)
from portal_api.projection import key_metadata, project_department, team_id_for, token_snapshot

router = APIRouter(prefix="/api/v1")
router.include_router(identity_routes.router)
router.include_router(session_routes.router)


_upstream_error = token_issue.upstream_error
_lock_token = token_issue.lock_token


def _conflict() -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, "already exists")


async def _department(session: SessionDep, department_id: uuid.UUID) -> Department:
    department = await session.get(Department, department_id)
    if department is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    return department


@router.get("/me", response_model=MeOut)
async def me(request: Request, session: SessionDep, principal: PrincipalDep) -> MeOut:
    # 员工侧第一次调用即登记账号、刷新最近登录时间（ADR-0022）
    account = None if principal.recovery else await staff.register_login(session, principal)
    await session.commit()
    employee = await employee_of(session, principal)
    member = await member_of(session, principal)
    # 客户成员：同步 IdP 已验证的邮箱（组织管理员的邮箱收通知邮件）
    if member is not None and notifications.sync_member_email(member, principal.email):
        await session.commit()
    permissions = await all_permissions(session, request.app.state.enforcer, principal)
    global_permissions = await staff.global_permissions(
        session, request.app.state.enforcer, principal
    )
    if not request.app.state.settings.internal_control_enabled:
        permissions -= INTERNAL_POINTS
        global_permissions -= INTERNAL_POINTS
    if getattr(request.app.state, "personal_lock", None) is None:
        permissions = {p for p in permissions if not p.startswith("personal_plan:")}
        global_permissions = {p for p in global_permissions if not p.startswith("personal_plan:")}
    elif {"channel:manage_experiment", "staff_role:manage"} <= global_permissions:
        global_permissions.add("personal_plan:delegate")
    return MeOut(
        global_permissions=sorted(global_permissions),
        subject=principal.subject,
        realm=principal.realm,
        platform_roles=sorted(principal.platform_roles),
        employee=EmployeeOut.model_validate(employee) if employee else None,
        member=MemberOut.model_validate(member) if member else None,
        permissions=sorted(permissions),
        account_disabled=bool(account and account.disabled),
    )


# ---- 部门 ----


@router.post(
    "/departments",
    response_model=DepartmentOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=INTERNAL_CONTROL,
)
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


@router.get("/departments", response_model=list[DepartmentOut], dependencies=INTERNAL_CONTROL)
async def list_departments(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[Department]:
    # 停用账号得到空集；部门成员、部门管理员与按数据范围授权的自定义角色各见其部门
    visible = await departments_allowing(
        session, request.app.state.enforcer, principal, "department", "read"
    )
    query = select(Department).order_by(Department.name)
    if visible is not None:
        if not visible:
            return []
        query = query.where(Department.id.in_(visible))
    return list((await session.scalars(query)).all())


# ---- 员工 ----


@router.post(
    "/departments/{department_id}/employees",
    response_model=EmployeeOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=INTERNAL_CONTROL,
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


@router.get(
    "/departments/{department_id}/employees",
    response_model=list[EmployeeOut],
    dependencies=INTERNAL_CONTROL,
)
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
    dependencies=INTERNAL_CONTROL,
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


@router.get("/departments/{department_id}/workspace", dependencies=INTERNAL_CONTROL)
async def department_workspace(
    department_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> DepartmentWorkspace:
    roles = await require(request, session, principal, department_id, "department", "read")
    permissions: set[str] = set()
    for role in roles:
        if role.startswith(CUSTOM):
            permissions.add(role.removeprefix(CUSTOM))
        else:
            permissions.update(role_permissions(request.app.state.enforcer, role))
    rows = await session.scalars(
        select(ProjectApplication)
        .join(Project)
        .where(Project.department_id == department_id)
        .order_by(ProjectApplication.name)
    )
    return DepartmentWorkspace(
        notices=await team_alerts.recent(session, department_id)
        if "token:manage" in permissions or "budget:approve" in permissions
        else [],
        permissions=sorted(permissions),
        applications=[ApplicationOut.model_validate(app) for app in rows],
    )


@router.post(
    "/departments/{department_id}/applications",
    dependencies=INTERNAL_CONTROL,
    status_code=201,
    response_model=ApplicationOut,
)
async def create_application(
    department_id: uuid.UUID,
    body: ApplicationIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ProjectApplication:
    await require(request, session, principal, department_id, "project", "manage")
    project = await session.get(Project, body.project_id)
    if project is None or project.department_id != department_id:
        raise HTTPException(404, "项目不属于所选部门")
    if not body.name.strip():
        raise HTTPException(422, "应用名称不能为空")
    app = ProjectApplication(project_id=project.id, name=body.name.strip())
    session.add(app)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(409, "该项目已登记同名应用") from exc
    await audit.append(
        session,
        actor,
        "application.create",
        "project_application",
        str(app.id),
        after={"department_id": department_id, "project_id": project.id, "name": app.name},
    )
    await session.commit()
    return app


@router.post(
    "/departments/{department_id}/role-bindings",
    response_model=RoleBindingOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=INTERNAL_CONTROL,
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
    candidate = await session.get(
        Employee, body.employee_id, with_for_update=True, populate_existing=True
    )
    if candidate is None or candidate.status != EmployeeStatus.ACTIVE:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "employee not found")
    me = await employee_of(session, principal)
    if me is not None and me.id == body.employee_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot appoint yourself")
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
    dependencies=INTERNAL_CONTROL,
)
async def issue_token(
    department_id: uuid.UUID,
    body: TokenIn,
    response: Response,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> IssuedTokenOut:
    department = await session.get(Department, department_id, with_for_update={"read": True})
    if department is None:
        raise HTTPException(404, "department not found")
    if department.status.value != "active":
        raise HTTPException(409, "department not active")
    try:
        # 部门须已开通内部实验权限才能把 exp/ 模型写进白名单（ADR-0018）
        check_token_models(
            body.models, customer=False, experiment_access=department.experiment_access
        )
    except ChannelRuleError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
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
    if body.application_id is not None:
        app = await session.get(ProjectApplication, body.application_id)
        if app is None or app.project_id != body.project_id:
            raise HTTPException(404, "应用不属于所选项目")
    if body.project_id is not None:
        project = await session.get(Project, body.project_id)
        if project is None or project.department_id != department_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found in department")

    # 与离职断权串行：持员工行共享锁复核在职后再落 pending。offboard_employee 对同一行加排他锁，
    # 所以它要么等这条 pending 提交后将其吊销，要么先停用员工让这里拒绝
    holder_now = await session.get(
        Employee, holder.id, with_for_update={"read": True}, populate_existing=True
    )
    # 部门也要复核：调岗（org_routes.update_employee）持排他锁检查「无有效令牌」后才改部门
    if (
        holder_now is None
        or holder_now.status != EmployeeStatus.ACTIVE
        or holder_now.department_id != department_id
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "employee not found in department")

    token = ApiToken(
        id=uuid.uuid4(),
        department_id=department_id,
        employee_id=holder.id,
        project_id=body.project_id,
        application_id=body.application_id,
        alias=body.alias,
        models=body.models,
        allowed_cidrs=body.allowed_cidrs,
        expires_at=datetime.now(UTC) + timedelta(minutes=body.ttl_minutes)
        if body.ttl_minutes
        else body.expires_at,
        portal_policy=body.metadata(),
    )
    issued = await token_issue.issue(session, litellm, actor, token)
    response.headers["Cache-Control"] = "no-store"
    return IssuedTokenOut(
        **TokenOut.model_validate(issued.token).model_dump(), key=issued.plaintext
    )


@router.get(
    "/departments/{department_id}/tokens",
    response_model=list[TokenOut],
    dependencies=INTERNAL_CONTROL,
)
async def list_tokens(
    department_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ApiToken]:
    await _department(session, department_id)
    roles = await require(request, session, principal, department_id, "department", "read")
    query = select(ApiToken).where(ApiToken.department_id == department_id)
    if not (
        roles & {"platform_admin", "dept_admin", "auditor"}
        or allowed(request.app.state.enforcer, roles, "token", "manage")
    ):
        me = await employee_of(session, principal)
        if me is None:
            return []
        query = query.where(ApiToken.employee_id == me.id)
    return list((await session.scalars(query.order_by(ApiToken.created_at))).all())


@router.post("/tokens/{token_id}/revoke", response_model=TokenOut)
async def revoke_token(
    token_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
    emergency_suffix: str | None = None,
) -> ApiToken:
    token = await _lock_token(session, token_id)
    if token.customer_org_id is not None:
        member = await member_of(session, principal)
        own = member is not None and token.member_id == member.id
        await require_org(
            request,
            session,
            principal,
            token.customer_org_id,
            "token",
            "revoke_own" if own else "manage",
        )
    else:
        me = await employee_of(session, principal)
        own = me is not None and token.employee_id == me.id
        await require(
            request,
            session,
            principal,
            token.department_id,
            "token",
            "revoke_own" if own else "manage",
        )
    if emergency_suffix is not None and emergency_suffix != str(token.id)[-4:]:
        raise HTTPException(422, "令牌 ID 后四位不符")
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
    from portal_api import token_guard

    active = await token_guard.contain(
        session,
        request.app.state.settings,
        token.id,
        "应急吊销" if emergency_suffix else "令牌撤销",
        emergency=bool(emergency_suffix),
    )
    await audit.append(
        session,
        actor,
        "token.emergency_revoke" if emergency_suffix else "token.revoke",
        "api_token",
        str(token.id),
        before=before,
        after={**token_snapshot(token), "in_flight": active},
    )
    await session.commit()
    return token


@router.put("/tokens/{token_id}/allowed-cidrs", response_model=TokenOut)
async def set_token_cidrs(
    token_id: uuid.UUID,
    body: TokenCidrsIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> ApiToken:
    """修改来源 IP 白名单（方案 5.17）。持有人改自己的令牌用 issue_own，改他人的用 manage。"""
    token = await _lock_token(session, token_id)
    if token.customer_org_id is not None:
        member = await member_of(session, principal)
        own = member is not None and token.member_id == member.id
        await require_org(
            request,
            session,
            principal,
            token.customer_org_id,
            "token",
            "issue_own" if own else "manage",
        )
    else:
        me = await employee_of(session, principal)
        own = me is not None and token.employee_id == me.id
        await require(
            request,
            session,
            principal,
            token.department_id,
            "token",
            "issue_own" if own else "manage",
        )
    # 签发中（pending）的 key 还没确定，已吊销的没有意义；只改生效中的令牌
    if token.status != TokenStatus.ACTIVE or not token.litellm_key_hash:
        raise HTTPException(status.HTTP_409_CONFLICT, f"token is {token.status}")
    if token.expires_at is not None and token.expires_at <= datetime.now(UTC):
        raise HTTPException(status.HTTP_409_CONFLICT, "token is expired")
    if list(token.allowed_cidrs) == body.allowed_cidrs:
        return token
    if (token.portal_policy or {}).get("pending"):
        raise HTTPException(409, "上次策略修改正在核对，请稍后再试")
    before = token_snapshot(token)
    token.allowed_cidrs = body.allowed_cidrs
    await check_issue_policy(session, token, actor)
    # 先改网关侧再提交：LiteLLM 失败时门户不显示新白名单（与吊销同序）
    try:
        await litellm.update_key_metadata(token.litellm_key_hash, key_metadata(token))
    except LiteLLMAdminError as exc:
        raise _upstream_error(exc) from exc
    await audit.append(
        session,
        actor,
        "token.set_allowed_cidrs",
        "api_token",
        str(token.id),
        before=before,
        after=token_snapshot(token),
    )
    await session.commit()
    return token
