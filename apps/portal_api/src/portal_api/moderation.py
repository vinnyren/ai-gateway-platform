"""内容安全的门户侧（方案 5.12）：违规计数与自动冻结、人工冻结、经审批解除冻结、关键词表。

- 自动冻结：`moderation-guard`（每分钟 CronJob）统计每个客户组织 24 小时内（且晚于上次解除
  冻结）的命中次数，达到阈值（运营配置，默认 5 次）即把组织置为「冻结」并审计，以非零退出告警，
  通知运营复核。网关只放行 active / overdue_suspended 的组织，冻结即拦截全部调用。
- 人工冻结：运营可直接冻结（收紧不需要复核），必须写原因。
- 解除冻结（maker-checker，方案 5.10「冻结解除」）：运营发起、合规或平台超管复核。解除后回到
  冻结前的状态（逾期停用中的组织回到逾期停用），并记下解除时间，之前的命中不再计数。
- 关键词表：运营增删，portal_worker 同步到 Valkey，网关 30 秒内生效。
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import audit, notifications, platform_settings
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.models import (
    Approval,
    ApprovalStatus,
    CustomerOrg,
    CustomerOrgStatus,
    ModerationEvent,
)

logger = logging.getLogger("portal_api.moderation")

SYSTEM_ACTOR = audit.Actor(subject="system:moderation", realm="system")
FREEZE_THRESHOLD = "moderation_freeze_threshold"
DEFAULT_FREEZE_THRESHOLD = 5
WINDOW = timedelta(hours=24)
_FREEZABLE = (CustomerOrgStatus.ACTIVE, CustomerOrgStatus.OVERDUE_SUSPENDED)


def freeze_state(org: CustomerOrg) -> dict[str, Any]:
    return {
        "status": org.status,
        "moderation_cleared_at": (
            org.moderation_cleared_at.isoformat() if org.moderation_cleared_at else None
        ),
    }


async def threshold(session: AsyncSession) -> int:
    return await platform_settings.get_int(session, FREEZE_THRESHOLD, DEFAULT_FREEZE_THRESHOLD)


async def set_threshold(session: AsyncSession, actor: audit.Actor, value: int, note: str) -> int:
    return await platform_settings.set_int(
        session, actor, FREEZE_THRESHOLD, value, DEFAULT_FREEZE_THRESHOLD, note
    )


def _counted() -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    # 保留命中和复核证据，申诉通过后只从冻结计数排除，不改动账单或直接解冻。
    cleared = select(Approval.target_id).where(
        Approval.type == APPEAL.type,
        Approval.status.in_([ApprovalStatus.APPROVED, ApprovalStatus.APPLIED]),
    )
    return (
        ModerationEvent.provider.notin_(["guard:log", "guard:mask", "guard:whole"]),
        ModerationEvent.event_id.notin_(cleared),
    )


async def recent_hits(session: AsyncSession, org: CustomerOrg, now: datetime) -> int:
    since = now - WINDOW
    if org.moderation_cleared_at is not None and org.moderation_cleared_at > since:
        since = org.moderation_cleared_at
    count: int | None = await session.scalar(
        select(func.count()).where(
            ModerationEvent.customer_org_id == org.id,
            *_counted(),
            ModerationEvent.occurred_at > since,
        )
    )
    return int(count or 0)


async def freeze(
    session: AsyncSession, actor: audit.Actor, org: CustomerOrg, note: str
) -> CustomerOrg:
    """调用方已锁行；只冻结 active / overdue_suspended 的组织。"""
    if org.status not in _FREEZABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"customer org is {org.status}")
    before = freeze_state(org)
    org.status = CustomerOrgStatus.FROZEN
    await session.flush()
    await audit.append(
        session,
        actor,
        "customer_org.freeze",
        "customer_org",
        str(org.id),
        before=before,
        after=freeze_state(org),
        note=note,
    )
    await notifications.notify(session, org, "frozen", {})
    return org


@dataclass
class GuardRun:
    frozen: list[str] = field(default_factory=list)


async def moderation_guard(
    sessionmaker: async_sessionmaker[AsyncSession], now: datetime | None = None
) -> GuardRun:
    now = now or datetime.now(UTC)
    run = GuardRun()
    async with sessionmaker() as session:
        limit = await threshold(session)
        candidates = list(
            await session.scalars(
                select(ModerationEvent.customer_org_id)
                .where(
                    *_counted(),
                    ModerationEvent.occurred_at > now - WINDOW,
                )
                .group_by(ModerationEvent.customer_org_id)
                .having(func.count() >= limit)
            )
        )
    for org_id in candidates:
        async with sessionmaker() as session, session.begin():
            org = await session.get(CustomerOrg, org_id, with_for_update=True)
            if org is None or org.status not in _FREEZABLE:
                continue
            hits = await recent_hits(session, org, now)
            if hits < limit:
                continue
            await freeze(
                session,
                SYSTEM_ACTOR,
                org,
                f"{hits} content safety hits within 24h (threshold {limit})",
            )
            run.frozen.append(str(org.id))
            logger.warning("customer org %s frozen: %d moderation hits", org.id, hits)
    return run


# ---- 解除冻结（maker-checker）----


class Unfreeze(BaseModel):
    pass


def _org_id(target_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(target_id)
    except ValueError as exc:
        raise ApprovalError(404, "customer org not found") from exc


async def _snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    org = await session.get(CustomerOrg, _org_id(target_id))
    if org is None:
        raise ApprovalError(404, "customer org not found")
    if org.status != CustomerOrgStatus.FROZEN:
        raise ApprovalError(409, f"customer org is {org.status}")
    return freeze_state(org)


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    org = await session.get(
        CustomerOrg, _org_id(approval.target_id), with_for_update=True, populate_existing=True
    )
    if org is None:
        raise ApprovalError(404, "customer org not found")
    if org.status != CustomerOrgStatus.FROZEN:
        raise ApprovalError(409, f"customer org is {org.status}")
    before = freeze_state(org)
    # 冻结前处于逾期停用（原授信另存着）就回到逾期停用，由 overdue-guard 判断能否恢复
    org.status = (
        CustomerOrgStatus.OVERDUE_SUSPENDED
        if org.suspended_credit_limit_micros is not None
        else CustomerOrgStatus.ACTIVE
    )
    org.moderation_cleared_at = datetime.now(UTC)
    await session.flush()
    return before, freeze_state(org)


async def _noop(*_args: object) -> None:
    return None


ORG_UNFREEZE = register(
    ApprovalKind(
        type="org_unfreeze",
        target_type="customer_org",
        payload_model=Unfreeze,
        submit_permission=("moderation", "unfreeze_request"),
        decide_permission=("moderation", "unfreeze_approve"),
        snapshot=_snapshot,
        apply=_apply,
        project=_noop,
        department_of=lambda _target: None,
    )
)


class Appeal(BaseModel):
    exclude_from_freeze: bool = True


async def _appeal_snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    event = await session.get(ModerationEvent, target_id)
    if not event:
        raise ApprovalError(404, "审核事件不存在")
    return {
        "organization": str(event.customer_org_id),
        "call_id": event.call_id,
        "stage": event.stage,
        "model": event.model,
        "labels": event.labels,
        "provider": event.provider,
        "occurred_at": event.occurred_at.isoformat(),
    }


async def _resolve_appeal(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    before = await _appeal_snapshot(session, approval.target_id)
    if before != approval.current:
        raise ApprovalError(409, "审核事件已变更，请重新核对")
    return before, {**before, **payload.model_dump()}


APPEAL = register(
    ApprovalKind(
        type="moderation_appeal",
        target_type="moderation_event",
        payload_model=Appeal,
        submit_permission=("moderation", "appeal"),
        decide_permission=("moderation", "unfreeze_approve"),
        snapshot=_appeal_snapshot,
        apply=_resolve_appeal,
        project=_noop,
        department_of=lambda _target: None,
    )
)
