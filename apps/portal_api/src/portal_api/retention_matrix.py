"""保留期限只能延长。两人复核可调整计划，保全、归档及实际删除仍受各存储约束。"""

from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import audit, governance
from portal_api.settings import Settings

# 标签及字段均为固定值；用户输入只作为 SQL 参数。
SOURCES = {
    "usage": (
        "调用结算",
        "usage_record",
        "occurred_at",
        "天",
        "核对归档和保全后按任务清理门户热数据",
    ),
    "audit": ("审计日志", "audit_log", "occurred_at", "天", "复验审计链及锚点，禁止在线删除"),
    "billing": ("账务流水", "ledger_txn", "created_at", "天", "核对过账凭证与备份，永久保留"),
    "review": ("审核记录", "moderation_event", "occurred_at", "月", "受保全和审核任务约束"),
    "metrics": (
        "任务指标",
        "maintenance_history",
        "finished_at",
        "天",
        "核对运行历史与任务归档，继续保留",
    ),
    "config": ("价格配置", "price_book", "published_at", "天", "核对价格历史及引用，继续保留"),
}


class Periods(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    usage: int = Field(ge=40, le=36500, default=90)
    audit: int = Field(ge=1, le=36500, default=365)
    billing: int = Field(ge=1, le=36500, default=3650)
    review: int = Field(ge=1, le=1200, default=6)
    metrics: int = Field(ge=1, le=36500, default=90)
    config: int = Field(ge=1, le=36500, default=365)


class PeriodChange(governance.ReviewIn):
    decision: Literal["propose", "approve", "reject"]
    periods: Periods | None = None


class MatrixRow(BaseModel):
    key: str
    name: str
    unit: str
    action: str
    minimum: int
    due: int
    first: datetime | None


class Matrix(BaseModel):
    revision: str
    active: Periods
    pending: Periods | None
    author: str | None
    reason: str | None
    rows: list[MatrixRow]
    as_of: datetime


RESOURCE = "retention_matrix"


def baseline(settings: Settings) -> Periods:
    return Periods(
        usage=settings.usage_record_retention_days, review=settings.moderation_retention_months
    )


async def effective(session: AsyncSession, settings: Settings) -> Periods:
    saved = await governance.latest_event(session, RESOURCE, "active")
    base = baseline(settings)
    if not saved:
        return base
    current = Periods.model_validate(saved.after)
    current.usage = max(current.usage, base.usage)
    current.review = max(current.review, base.review)
    return current


async def matrix(session: AsyncSession, settings: Settings) -> Matrix:
    active = await effective(session, settings)
    last = await governance.latest_event(session, RESOURCE, "decision")
    proposal = last if last and last.action == "retention.propose" else None
    stamp = governance.digest([active.model_dump(), last.id if last else None])
    rows = []
    now = datetime.now(UTC)
    for key, (name, table, col, unit, action) in SOURCES.items():
        interval = "month" if unit == "月" else "day"
        query = text(
            f"SELECT min({col}),count(*) FROM {table} "
            f"WHERE {col}<CAST(:now AS timestamptz) -"
            f" CAST(:period AS integer) * interval '1 {interval}'"
        )
        first, due = (
            await session.execute(query, {"now": now, "period": active.model_dump()[key]})
        ).one()
        floor = baseline(settings).model_dump()[key] if key in {"usage", "review"} else 1
        rows.append(
            MatrixRow(
                key=key, name=name, unit=unit, minimum=floor, action=action, first=first, due=due
            )
        )
    return Matrix(
        active=active,
        pending=Periods.model_validate(proposal.after) if proposal else None,
        reason=proposal.note if proposal else None,
        author=proposal.actor if proposal else None,
        rows=rows,
        as_of=now,
        revision=stamp,
    )


async def change(
    session: AsyncSession, actor: audit.Actor, settings: Settings, body: PeriodChange
) -> None:
    await governance.lock(session, RESOURCE)
    state = await matrix(session, settings)
    governance.check_revision(body.revision, state.revision)
    if body.decision == "propose":
        if state.pending or not body.periods or body.periods == state.active:
            raise HTTPException(409, "存在待复核申请或期限未变更")
        selected = body.periods
    else:
        if not state.pending or body.periods is not None:
            raise HTTPException(409, "请按原始申请复核")
        if state.author == actor.subject:
            raise HTTPException(403, "请交由另一位管理人员复核")
        selected = state.pending
    base = baseline(settings)
    if body.decision != "reject" and (selected.usage < base.usage or selected.review < base.review):
        raise HTTPException(409, "不得低于部署保留期限")
    before = state.active.model_dump()
    await audit.append(
        session,
        actor,
        f"retention.{body.decision}",
        RESOURCE,
        "decision",
        before=before,
        after=selected.model_dump(),
        note=body.note,
    )
    if body.decision == "approve":
        await audit.append(
            session,
            actor,
            "retention.activate",
            RESOURCE,
            "active",
            before=before,
            after=selected.model_dump(),
            note=body.note,
        )
    await session.commit()
