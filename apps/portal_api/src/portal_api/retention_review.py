"""留存配置快照和独立复核。只展示实际配置、签核与任务摘要，不提供清理入口。"""

from datetime import UTC, date, datetime
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.retention_hold import holds
from portal_api import audit, compliance, run_center
from portal_api.governance import (
    RETENTION,
    Evidence,
    ReviewIn,
    check_revision,
    digest,
    latest_event,
)
from portal_api.models import AuditLog, ComplianceSignoff, CustomerOrg, Department
from portal_api.retention import MIN_USAGE_RECORD_DAYS
from portal_api.retention_evidence import Inspection
from portal_api.settings import Settings


class RetentionPolicy(BaseModel):
    content_months: int
    usage_days: int
    moderation_months: int
    anchor_days: int | None
    retrieval_enabled: bool
    departments: int
    retaining_departments: int
    department_policy_hash: str
    signed_months: int | None
    signed_by: str | None
    signed_at: datetime | None
    evidence_hours: int
    storage_version: str


class RetentionTask(BaseModel):
    label: str
    state: str
    finished_at: datetime | None
    run_id: int | None


class HoldIn(ReviewIn):
    kind: Literal["department", "customer_org"]
    principal_id: UUID
    since: date
    until: date


class Capture(BaseModel):
    event_id: int
    source: str
    row_count: int
    sha256: str
    occurred_at: datetime


class Hold(Evidence):
    captures: list[Capture]
    kind: str
    principal_id: UUID
    since: date
    until: date


class PolicyReview(Evidence):
    signed_by: str | None
    signed_at: datetime | None
    signed_months: int | None


def _policy_review(event: AuditLog) -> PolicyReview:
    policy = (event.after or {}).get("policy")
    saved = policy if isinstance(policy, dict) else {}
    return PolicyReview(
        id=event.id,
        actor=event.actor,
        occurred_at=event.occurred_at,
        note=event.note,
        signed_by=saved.get("signed_by"),
        signed_at=saved.get("signed_at"),
        signed_months=saved.get("signed_months"),
    )


class RetentionReview(BaseModel):
    revision: str
    policy: RetentionPolicy
    tasks: list[RetentionTask]
    blockers: list[str]
    reviewed: bool
    latest: Evidence | None
    history: list[PolicyReview]
    holds: list[Hold]
    basis: str
    inspection: Inspection | None
    inspected_by: Evidence | None
    evidence_state: Literal["unknown", "expired", "stale", "ok", "failed"]
    execution_state: Literal["failed", "ok", "unknown", "stale"]
    healthy: bool


async def status(
    session: AsyncSession, settings: Settings, retrieval_enabled: bool, anchor_days: int | None
) -> RetentionReview:
    signed = await session.get(ComplianceSignoff, compliance.RETENTION_ITEM)
    departments = (
        await session.execute(
            select(Department.id, Department.retain_content).order_by(Department.id)
        )
    ).all()
    policy = RetentionPolicy(
        content_months=settings.content_retention_months,
        usage_days=settings.usage_record_retention_days,
        moderation_months=settings.moderation_retention_months,
        anchor_days=anchor_days,
        retrieval_enabled=retrieval_enabled,
        departments=len(departments),
        retaining_departments=sum(enabled for _, enabled in departments),
        department_policy_hash=digest([(str(key), enabled) for key, enabled in departments]),
        signed_months=signed.value if signed else None,
        signed_by=signed.signed_by if signed else None,
        signed_at=signed.signed_at if signed else None,
        evidence_hours=settings.retention_evidence_hours,
        storage_version=digest(
            [
                settings.s3_endpoint,
                settings.s3_bucket,
                settings.usage_archive_bucket,
                settings.audit_anchor_bucket,
                settings.clickhouse_url,
                settings.clickhouse_database,
            ]
        ),
    )
    tasks = [
        RetentionTask(
            label=item.label,
            state=item.state,
            finished_at=item.latest.finished_at if item.latest else None,
            run_id=item.latest.id if item.latest else None,
        )
        for item in await run_center.overview(session, True)
        if item.group == "审计与留存"
    ]
    blockers = []
    if not signed:
        blockers.append("请先在合规与开户中签核调用内容留存期限")
    elif policy.signed_months != policy.content_months:
        blockers.append("签核月数与部署配置不一致")
    if (
        policy.usage_days < MIN_USAGE_RECORD_DAYS
        or min(policy.content_months, policy.moderation_months) < 1
    ):
        blockers.append("存在无效的留存期限，请核实部署配置")
    history = list(
        await session.scalars(
            select(AuditLog)
            .where(AuditLog.resource_type == RETENTION, AuditLog.resource_id == "policy")
            .order_by(AuditLog.id.desc())
            .limit(10)
        )
    )
    event = history[0] if history else None
    active = [
        Hold.model_validate({**row, "captures": []})
        for row in (
            await session.execute(
                select(holds, AuditLog.actor, AuditLog.occurred_at, AuditLog.note)
                .join(AuditLog, AuditLog.id == holds.c.id)
                .where(holds.c.release_id.is_(None))
                .order_by(holds.c.id.desc())
            )
        ).mappings()
    ]
    by_id = {hold.id: hold for hold in active}
    if active:
        snapshots = (
            await session.execute(
                text("""
            SELECT DISTINCT ON (c.hold_id,c.source)
                c.hold_id, c.source, c.row_count, c.sha256, c.event_id, a.occurred_at
            FROM retention_capture c
            JOIN retention_hold h ON h.id=c.hold_id
            JOIN audit_log a ON a.id=c.event_id
            WHERE h.release_id IS NULL
            ORDER BY c.hold_id,c.source,c.event_id DESC
        """)
            )
        ).mappings()
        for snapshot in snapshots:
            if hold := by_id.get(snapshot["hold_id"]):
                hold.captures.append(Capture.model_validate(snapshot))
    policy_data = policy.model_dump(mode="json")
    reviewed = bool(event and event.after and event.after.get("policy") == policy_data)
    hold_event = await latest_event(session, RETENTION, "hold")
    basis = digest([policy_data, hold_event.id if hold_event else None])
    last_check = await latest_event(session, RETENTION, "inspection")
    inspection = Inspection.model_validate(last_check.after) if last_check else None
    evidence_state: Literal["unknown", "expired", "stale", "ok", "failed"] = "unknown"
    if inspection:
        if inspection.basis != basis:
            evidence_state = "stale"
        elif inspection.valid_until <= datetime.now(UTC):
            evidence_state = "expired"
        elif any(c.state == "failed" for c in inspection.checks):
            evidence_state = "failed"
        elif inspection.checks and all(c.state == "ok" for c in inspection.checks):
            evidence_state = "ok"
    states = {task.state for task in tasks}
    execution: Literal["ok", "failed", "unknown", "stale"] = (
        "failed"
        if "failed" in states
        else "stale"
        if "stale" in states
        else "ok"
        if states == {"ok"}
        else "unknown"
    )
    return RetentionReview(
        revision=digest(
            [
                basis,
                event.id if event else None,
                last_check.id if last_check else None,
                [c.event_id for h in active for c in h.captures],
                [[task.run_id, task.state] for task in tasks],
                evidence_state,
            ]
        ),
        basis=basis,
        holds=active,
        history=[_policy_review(row) for row in history],
        inspection=inspection,
        inspected_by=Evidence.model_validate(last_check, from_attributes=True)
        if last_check
        else None,
        evidence_state=evidence_state,
        execution_state=execution,
        healthy=reviewed and not blockers and evidence_state == "ok" and execution == "ok",
        policy=policy,
        tasks=tasks,
        blockers=blockers,
        reviewed=reviewed,
        latest=Evidence.model_validate(event, from_attributes=True) if event else None,
    )


async def attest(
    session: AsyncSession, actor: audit.Actor, review: RetentionReview, body: ReviewIn
) -> None:
    check_revision(body.revision, review.revision)
    if review.blockers:
        raise HTTPException(409, "留存配置尚未满足复核条件")
    if actor.subject == review.policy.signed_by:
        raise HTTPException(403, "签核人与复核人必须不同")
    await audit.append(
        session,
        actor,
        "governance.retention_review",
        RETENTION,
        "policy",
        before={"event_id": review.latest.id if review.latest else None},
        after={
            "policy": review.policy.model_dump(mode="json"),
            "tasks": [task.model_dump(mode="json") for task in review.tasks],
            "inspection_id": review.inspected_by.id if review.inspected_by else None,
            "holds": [hold.id for hold in review.holds],
        },
        note=body.note,
    )


async def freeze(
    session: AsyncSession, actor: audit.Actor, review: RetentionReview, body: HoldIn
) -> None:
    check_revision(body.revision, review.revision)
    if body.since.year < 1900 or body.until.year > 2299:
        raise HTTPException(422, "保全日期须在 1900 至 2299 年间")
    if body.until < body.since:
        raise HTTPException(422, "结束日期不能早于开始日期")
    subject: Department | CustomerOrg | None
    if body.kind == "department":
        subject = await session.get(Department, body.principal_id)
    else:
        subject = await session.get(CustomerOrg, body.principal_id)
    if subject is None:
        raise HTTPException(404, "保全主体不存在")
    if any(
        h.kind == body.kind
        and h.principal_id == body.principal_id
        and h.since == body.since
        and h.until == body.until
        for h in review.holds
    ):
        raise HTTPException(409, "该范围已冻结")
    scope = body.model_dump(exclude={"revision", "note"})
    event = await audit.append(
        session, actor, "governance.hold_create", RETENTION, "hold", after=scope, note=body.note
    )
    await session.execute(holds.insert().values(id=event.id, **scope))


async def release(
    session: AsyncSession, actor: audit.Actor, review: RetentionReview, hold_id: int, body: ReviewIn
) -> None:
    check_revision(body.revision, review.revision)
    hold = next((h for h in review.holds if h.id == hold_id), None)
    if hold is None:
        raise HTTPException(409, "保全已解除或不存在")
    if hold.actor == actor.subject:
        raise HTTPException(403, "解除保全须由另一位治理人员确认")
    event = await audit.append(
        session,
        actor,
        "governance.hold_release",
        RETENTION,
        "hold",
        before={"hold_id": hold.id},
        note=body.note,
    )
    await session.execute(holds.update().where(holds.c.id == hold.id).values(release_id=event.id))
