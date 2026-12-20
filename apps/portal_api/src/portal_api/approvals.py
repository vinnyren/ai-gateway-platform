"""maker-checker 审批（方案 5.10）。

一张通用审批单 + 代码里注册的审批类型。生命周期：

    pending ──approve──▶ approved ──网关侧生效──▶ applied
       │                    └── 投影失败时停在 approved，由 reapply_approved 重放
       ├──reject──▶ rejected
       └──cancel──▶ cancelled（仅发起人）

规则：
- 复核人不得是发起人（代码检查 + 数据库约束兜底）
- 批准时，门户侧变更与审批状态、审计在同一事务提交；之后再投影到网关。
  投影是幂等的「以门户状态全量覆盖」，所以重放安全
- 同一对象同一类型同时只能有一张待审单（部分唯一索引）
"""

import builtins
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from portal_api import audit
from portal_api.models import Approval, ApprovalStatus, AuditLog


class ApprovalError(Exception):
    """业务规则拒绝。code 对应 HTTP 状态。"""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class CacheProjection:
    publish: Callable[[AsyncSession, str, str], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ApprovalKind:
    type: str
    target_type: str
    payload_model: builtins.type[BaseModel]
    # 权限：(obj, act)，在目标所属部门域内校验
    submit_permission: tuple[str, str]
    decide_permission: tuple[str, str]
    # 目标当前状态快照（随审批单保存，供复核人对照）；目标不存在时抛 ApprovalError(404)
    snapshot: Callable[[AsyncSession, str], Awaitable[dict[str, Any]]]
    # 门户侧生效：在批准事务内执行，返回 (before, after) 供审计。
    # 收到的审批单已记下复核人（checker），状态仍是 pending
    apply: Callable[
        [AsyncSession, Approval, BaseModel], Awaitable[tuple[dict[str, Any], dict[str, Any]]]
    ]
    # 网关侧生效：提交后执行，必须幂等
    project: Callable[[AsyncSession, LiteLLMAdmin, str], Awaitable[None]] | CacheProjection
    # 目标所属部门（权限域），平台级审批返回 None
    department_of: Callable[[str], uuid.UUID | None]


REGISTRY: dict[str, ApprovalKind] = {}


def register(kind: ApprovalKind) -> ApprovalKind:
    REGISTRY[kind.type] = kind
    return kind


def kind_of(approval: Approval) -> ApprovalKind:
    return REGISTRY[approval.type]


def parse_payload(kind: ApprovalKind, raw: dict[str, Any]) -> BaseModel:
    try:
        return kind.payload_model.model_validate(raw)
    except ValidationError as exc:
        raise ApprovalError(422, str(exc)) from exc


def approval_snapshot(approval: Approval) -> dict[str, Any]:
    return {
        "type": approval.type,
        "target_id": approval.target_id,
        "payload": approval.payload,
        "status": approval.status,
        "maker": approval.maker,
        "checker": approval.checker,
    }


class ApprovalFlow(BaseModel):
    kind: str
    review_hours: int = Field(ge=1, le=720, default=48)
    reviewers: int = Field(ge=1, le=2, default=1)
    revision: int = 0


async def flow_of(session: AsyncSession, kind: str) -> ApprovalFlow:
    event = await session.scalar(
        select(AuditLog)
        .where(AuditLog.resource_type == "approval_flow", AuditLog.resource_id == kind)
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    if not event:
        return ApprovalFlow(kind=kind)
    return ApprovalFlow.model_validate({**(event.after or {}), "revision": event.id})


async def submit(
    session: AsyncSession,
    actor: audit.Actor,
    kind: ApprovalKind,
    target_id: str,
    payload: BaseModel,
    reason: str,
) -> Approval:
    flow = await flow_of(session, kind.type)
    approval = Approval(
        reviewers=flow.reviewers,
        review_hours=flow.review_hours,
        id=uuid.uuid4(),
        type=kind.type,
        target_type=kind.target_type,
        target_id=target_id,
        department_id=kind.department_of(target_id),
        payload=payload.model_dump(mode="json"),
        current=await kind.snapshot(session, target_id),
        reason=reason,
        status=ApprovalStatus.PENDING,
        maker=actor.subject,
    )
    session.add(approval)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ApprovalError(409, "a pending approval already exists for this target") from exc
    await audit.append(
        session,
        actor,
        "approval.submit",
        "approval",
        str(approval.id),
        after=approval_snapshot(approval),
        note=reason,
    )
    return approval


async def lock(session: AsyncSession, approval_id: uuid.UUID) -> Approval:
    approval = await session.get(
        Approval, approval_id, with_for_update=True, populate_existing=True
    )
    if approval is None:
        raise ApprovalError(404, "approval not found")
    return approval


def _require_pending(approval: Approval) -> None:
    if approval.status != ApprovalStatus.PENDING:
        raise ApprovalError(409, f"approval is {approval.status}")


async def approve(
    session: AsyncSession, actor: audit.Actor, approval: Approval, note: str | None
) -> None:
    """调用方已加锁并校验复核权限；本函数完成门户侧生效，调用方负责提交。"""
    _require_pending(approval)
    if actor.subject == approval.maker:
        raise ApprovalError(403, "maker cannot approve their own request")
    if approval.first_checker == actor.subject:
        raise ApprovalError(403, "首位复核人不能重复审批")
    if approval.reviewers == 2:
        if not note or not note.strip():
            raise ApprovalError(422, "两级复核必须填写意见")
        if not approval.first_checker:
            approval.first_checker = actor.subject
            approval.first_note = note
            await audit.append(
                session,
                actor,
                "approval.first_review",
                "approval",
                str(approval.id),
                after=approval_snapshot(approval),
                note=note,
            )
            return
    kind = kind_of(approval)
    before_approval = approval_snapshot(approval)
    approval.checker = actor.subject
    target_before, target_after = await kind.apply(
        session, approval, parse_payload(kind, approval.payload)
    )
    approval.status = ApprovalStatus.APPROVED
    approval.decision_note = note
    approval.decided_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "approval.approve",
        "approval",
        str(approval.id),
        before=before_approval,
        after=approval_snapshot(approval),
        note=note,
    )
    await audit.append(
        session,
        actor,
        f"{kind.type}.apply",
        kind.target_type,
        approval.target_id,
        before=target_before,
        after=target_after,
        note=f"approval {approval.id}",
    )


async def reject(session: AsyncSession, actor: audit.Actor, approval: Approval, note: str) -> None:
    _require_pending(approval)
    if actor.subject == approval.maker:
        raise ApprovalError(403, "maker cannot reject their own request; cancel it instead")
    if approval.first_checker == actor.subject:
        raise ApprovalError(403, "首位复核人不能重复审批")
    before = approval_snapshot(approval)
    approval.status = ApprovalStatus.REJECTED
    approval.checker = actor.subject
    approval.decision_note = note
    approval.decided_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "approval.reject",
        "approval",
        str(approval.id),
        before=before,
        after=approval_snapshot(approval),
        note=note,
    )


async def cancel(session: AsyncSession, actor: audit.Actor, approval: Approval) -> None:
    _require_pending(approval)
    if actor.subject != approval.maker:
        raise ApprovalError(403, "only the maker can cancel")
    before = approval_snapshot(approval)
    approval.status = ApprovalStatus.CANCELLED
    approval.decided_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "approval.cancel",
        "approval",
        str(approval.id),
        before=before,
        after=approval_snapshot(approval),
    )


SYSTEM_ACTOR = audit.Actor(subject="system:approval", realm="system")


async def project_and_mark_applied(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: LiteLLMAdmin,
    approval_id: uuid.UUID,
    *,
    gateway_valkey_url: str = "",
) -> bool:
    """把已批准的变更投影到网关并标记 applied。网关失败返回 False，审批单保持 approved。

    持审批单行锁完成投影，避免两个重放者交错；投影读取的是门户当前状态，
    因此即便后续又有新的审批生效，重放也只会写入最新状态。
    """
    async with sessionmaker() as session, session.begin():
        approval = await lock(session, approval_id)
        if approval.status != ApprovalStatus.APPROVED:
            return approval.status == ApprovalStatus.APPLIED
        try:
            project = kind_of(approval).project
            if isinstance(project, CacheProjection):
                await project.publish(session, gateway_valkey_url, approval.target_id)
            else:
                await project(session, litellm, approval.target_id)
        except LiteLLMAdminError:
            return False
        approval.status = ApprovalStatus.APPLIED
        approval.applied_at = datetime.now(UTC)
        await audit.append(
            session,
            SYSTEM_ACTOR,
            "approval.applied",
            "approval",
            str(approval.id),
            after=approval_snapshot(approval),
        )
    return True


async def reapply_approved(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: LiteLLMAdmin,
    *,
    gateway_valkey_url: str = "",
) -> tuple[int, int]:
    """重放所有停在 approved 的审批单。返回 (成功数, 仍失败数)。"""
    async with sessionmaker() as session:
        ids = (
            await session.scalars(
                select(Approval.id)
                .where(Approval.status == ApprovalStatus.APPROVED)
                .order_by(Approval.decided_at)
            )
        ).all()
    ok = failed = 0
    for approval_id in ids:
        if await project_and_mark_applied(
            sessionmaker, litellm, approval_id, gateway_valkey_url=gateway_valkey_url
        ):
            ok += 1
        else:
            failed += 1
    return ok, failed
