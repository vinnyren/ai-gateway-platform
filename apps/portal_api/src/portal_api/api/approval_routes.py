"""审批与部门预算 API。"""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import select

from portal_api import approvals, channels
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
from portal_api.authz import allowed, employee_of, roles_in
from portal_api.budget import DEPARTMENT_BUDGET
from portal_api.models import Approval, ApprovalStatus, Department, RoleBinding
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


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    status_: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
) -> list[Approval]:
    query = select(Approval).order_by(Approval.created_at.desc()).limit(500)
    if status_ is not None:
        query = query.where(Approval.status == status_)
    roles = await roles_in(session, principal, None)
    if allowed(request.app.state.enforcer, roles, "approval", "read"):
        pass
    else:
        # 部门管理员：只看自己管理的部门
        employee = await employee_of(session, principal)
        if employee is None:
            return []
        managed = (
            await session.scalars(
                select(RoleBinding.department_id).where(
                    RoleBinding.employee_id == employee.id, RoleBinding.role == "dept_admin"
                )
            )
        ).all()
        query = query.where(Approval.department_id.in_(managed))
    return list((await session.scalars(query)).all())


async def _load_for(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    approval_id: uuid.UUID,
    permission: str,
) -> Approval:
    """加锁读取审批单并在其部门域内校验权限。permission: submit / decide / read。"""
    try:
        approval = await approvals.lock(session, approval_id)
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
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
    # 网关侧生效；失败时审批单停在 approved，由重放任务收尾，调用方从 status 得知
    await approvals.project_and_mark_applied(request.app.state.sessionmaker, litellm, approval.id)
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
