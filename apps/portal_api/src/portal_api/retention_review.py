"""留存配置快照和独立复核。只展示实际配置、签核与任务摘要，不提供清理入口。"""

from datetime import datetime

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import audit, compliance, run_center
from portal_api.governance import (
    RETENTION,
    Evidence,
    ReviewIn,
    check_revision,
    digest,
    latest_event,
)
from portal_api.models import ComplianceSignoff, Department
from portal_api.retention import MIN_USAGE_RECORD_DAYS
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


class RetentionTask(BaseModel):
    label: str
    state: str
    finished_at: datetime | None
    run_id: int | None


class RetentionReview(BaseModel):
    revision: str
    policy: RetentionPolicy
    tasks: list[RetentionTask]
    blockers: list[str]
    reviewed: bool
    latest: Evidence | None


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
    event = await latest_event(session, RETENTION, "policy")
    return RetentionReview(
        revision=digest([policy.model_dump(mode="json"), event.id if event else None]),
        policy=policy,
        tasks=tasks,
        blockers=blockers,
        reviewed=bool(
            event and event.after and event.after.get("policy") == policy.model_dump(mode="json")
        ),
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
        },
        note=body.note,
    )
