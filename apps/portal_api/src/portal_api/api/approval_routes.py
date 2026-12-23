"""审批与部门预算 API。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from portal_api import approvals, audit, channels, governance
from portal_api.api.deps import (
    INTERNAL_CONTROL,
    ActorDep,
    LiteLLMDep,
    PrincipalDep,
    SessionDep,
    require,
)
from portal_api.api.schemas import (
    ApprovalOut,
    BudgetRequestIn,
    DecisionIn,
    RejectIn,
)
from portal_api.auth import STAFF_REALM
from portal_api.authz import allowed, departments_allowing, roles_in, staff_account
from portal_api.budget import DEPARTMENT_BUDGET
from portal_api.lens_policy import LENS_GUARD
from portal_api.models import Approval, ApprovalStatus, Department
from portal_api.price_book import PRICE_BOOK_PUBLISH

router = APIRouter(prefix="/api/v1")


def _http(exc: approvals.ApprovalError) -> HTTPException:
    return HTTPException(exc.code, str(exc))


@router.post(
    "/departments/{department_id}/budget-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=INTERNAL_CONTROL,
)
async def request_budget_change(
    department_id: uuid.UUID,
    body: BudgetRequestIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    if await session.get(Department, department_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    await require(request, session, principal, department_id, *DEPARTMENT_BUDGET.submit_permission)
    try:
        payload = approvals.parse_payload(
            DEPARTMENT_BUDGET, body.model_dump(include={"amount_micros", "period"})
        )
        approval = await approvals.submit(
            session, actor, DEPARTMENT_BUDGET, str(department_id), payload, body.reason
        )
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
    await session.commit()
    return approval


_DEPARTMENT_APPROVAL_POINTS = (
    ("budget", "request"),
    ("budget", "approve"),
    ("content_retention", "request"),
    ("content_retention", "approve"),
    ("content", "request_access"),
    ("content", "approve_access"),
)


class FlowChange(approvals.ApprovalFlow):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


def allowed_kinds(request: Request) -> list[str]:
    return [
        name
        for name in sorted(approvals.REGISTRY)
        if request.app.state.settings.internal_control_enabled or not name.startswith("department_")
    ]


@router.get("/approval-flows")
async def list_flows(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[approvals.ApprovalFlow]:
    await require(request, session, principal, None, "staff_role", "manage")
    return [await approvals.flow_of(session, k) for k in allowed_kinds(request)]


@router.put("/approval-flows", status_code=204)
async def change_flow(
    body: FlowChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> None:
    await require(request, session, principal, None, "staff_role", "manage")
    if body.kind not in allowed_kinds(request):
        raise HTTPException(422, "未知审批类型")
    await governance.lock(session, "flow:" + body.kind)
    current = await approvals.flow_of(session, body.kind)
    if current.revision != body.revision:
        raise HTTPException(409, "审批流程已调整，请刷新")
    await audit.append(
        session,
        actor,
        "approval.configure",
        "approval_flow",
        body.kind,
        before=current.model_dump(),
        after=body.model_dump(exclude={"revision", "reason"}),
        note=body.reason,
    )
    await session.commit()


class BudgetInbox(BaseModel):
    pending: int = 0
    rejected_id: uuid.UUID | None = None
    rejected_note: str | None = None


@router.get("/budget-inbox")
async def budget_inbox(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> BudgetInbox:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "staff only")
    if not request.app.state.settings.internal_control_enabled:
        return BudgetInbox()
    account = await staff_account(session, principal)
    if account and account.disabled:
        return BudgetInbox()
    scope = await departments_allowing(
        session, request.app.state.enforcer, principal, "budget", "approve"
    )
    budget = Approval.type == DEPARTMENT_BUDGET.type
    todo = (
        select(func.count())
        .select_from(Approval)
        .where(
            budget,
            Approval.status == ApprovalStatus.PENDING,
            Approval.maker != principal.subject,
            Approval.first_checker.is_distinct_from(principal.subject),
        )
    )
    if scope is not None:
        todo = todo.where(Approval.department_id.in_(scope))
    last = await session.scalar(
        select(Approval)
        .where(
            budget,
            Approval.maker == principal.subject,
            Approval.status == ApprovalStatus.REJECTED,
            Approval.decided_at >= datetime.now(UTC) - timedelta(days=1),
        )
        .order_by(Approval.decided_at.desc())
        .limit(1)
    )
    return BudgetInbox(
        pending=(await session.scalar(todo)) or 0,
        rejected_id=last.id if last else None,
        rejected_note=last.decision_note if last else None,
    )


class ApprovalItemOut(ApprovalOut):
    can_decide: bool = False
    can_cancel: bool = False


@router.get("/approvals", response_model=list[ApprovalItemOut])
async def list_approvals(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    status_: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
) -> list[ApprovalItemOut]:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "staff only")
    query = select(Approval).order_by(Approval.created_at.desc()).limit(500)
    internal = request.app.state.settings.internal_control_enabled
    if not internal:
        query = query.where(Approval.department_id.is_(None))
    if status_ is not None:
        query = query.where(Approval.status == status_)
    enforcer = request.app.state.enforcer
    # 智能观测的审批内容带跨组织追踪证据，须同时具备全局观测权限。
    if not allowed(enforcer, await roles_in(session, principal, None), "observability", "read"):
        query = query.where(Approval.type.not_in((LENS_GUARD.type, "lens_export")))
    visible = await departments_allowing(session, enforcer, principal, "approval", "read")
    if visible is not None:
        account = await staff_account(session, principal)
        if account is not None and account.disabled:
            return []
        # 能在部门里发起或审批部门类申请的，看得到这些部门的审批单（含数据范围授予的自定义角色）
        for obj, act in _DEPARTMENT_APPROVAL_POINTS if internal else ():
            more = await departments_allowing(session, enforcer, principal, obj, act)
            if more is None:
                # 部门权限即使覆盖全部部门，也不扩大到平台类审批。
                query = query.where(
                    or_(Approval.department_id.is_not(None), Approval.maker == principal.subject)
                )
                visible = None
                break
            visible |= more
    if visible is not None:
        # 自己提交的申请总能看到（撤回、看结果、调阅）
        query = query.where(
            or_(Approval.department_id.in_(visible), Approval.maker == principal.subject)
        )
    # 在列表和抽屉复用审批类型注册表。动作的授权仍由各写接口独立验证。
    roles: dict[uuid.UUID | None, set[str]] = {}
    items = []
    for approval in (await session.scalars(query)).all():
        item = ApprovalItemOut.model_validate(approval)
        if approval.status == ApprovalStatus.PENDING:
            department = approval.department_id
            if department not in roles:
                roles[department] = await roles_in(session, principal, department)
            kind = approvals.kind_of(approval)
            mine = approval.maker == principal.subject
            item.can_decide = (
                not mine
                and approval.first_checker != principal.subject
                and allowed(enforcer, roles[department], *kind.decide_permission)
            )
            item.can_cancel = mine and allowed(enforcer, roles[department], *kind.submit_permission)
        items.append(item)
    return items


async def _load_for(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    approval_id: uuid.UUID,
    permission: str,
) -> Approval:
    """加锁读取审批单并在其部门域内校验权限。permission: submit / decide / read。"""
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "staff only")
    try:
        approval = await approvals.lock(session, approval_id)
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
    if (
        approval.department_id is not None
        and not request.app.state.settings.internal_control_enabled
    ):
        raise HTTPException(404, "not found")
    if approval.type in (LENS_GUARD.type, "lens_export"):
        await require(request, session, principal, None, "observability", "read")
    kind = approvals.kind_of(approval)
    obj, act = {
        "submit": kind.submit_permission,
        "decide": kind.decide_permission,
        "read": ("approval", "read"),
    }[permission]
    await require(request, session, principal, approval.department_id, obj, act)
    return approval


@router.get("/approvals/{approval_id}", response_model=ApprovalOut)
async def get_approval(
    approval_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> Approval:
    return await _load_for(request, session, principal, approval_id, "read")


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalOut)
async def approve(
    approval_id: uuid.UUID,
    body: DecisionIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> Approval:
    approval = await _load_for(request, session, principal, approval_id, "decide")
    try:
        await approvals.approve(session, actor, approval, body.note)
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
    await session.commit()
    if approval.status == ApprovalStatus.PENDING:
        return approval
    # 网关侧生效；失败时审批单停在 approved，由重放任务收尾，调用方从 status 得知
    settings = request.app.state.settings
    await approvals.project_and_mark_applied(
        request.app.state.sessionmaker,
        litellm,
        approval.id,
        gateway_valkey_url=settings.gateway_valkey_url or settings.valkey_url,
    )
    if approval.type == PRICE_BOOK_PUBLISH.type:
        # 新价目表的渠道成本价同步到 LiteLLM 部署（部门原生预算按它计花费）；
        # 失败记在渠道的 projection_error 上，由 project-channels 任务重试
        await channels.project_all(
            request.app.state.sessionmaker, litellm, request.app.state.channel_box
        )
    await session.refresh(approval)
    return approval


@router.post("/approvals/{approval_id}/reject", response_model=ApprovalOut)
async def reject(
    approval_id: uuid.UUID,
    body: RejectIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    approval = await _load_for(request, session, principal, approval_id, "decide")
    try:
        await approvals.reject(session, actor, approval, body.note)
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
    await session.commit()
    return approval


@router.post("/approvals/{approval_id}/cancel", response_model=ApprovalOut)
async def cancel(
    approval_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    approval = await _load_for(request, session, principal, approval_id, "submit")
    try:
        await approvals.cancel(session, actor, approval)
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
    await session.commit()
    return approval
