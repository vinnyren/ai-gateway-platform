"""任务故障的站内告警和处置。所有写入都绑定当前事件版本。"""

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from portal_api import audit, run_center
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require

router = APIRouter()


class Incident(BaseModel):
    id: int
    label: str
    task: str
    opened_at: datetime
    last_at: datetime
    recovered_at: datetime | None
    occurrences: int
    run_id: int
    owner: str | None
    acknowledged_at: datetime | None
    muted_until: datetime | None
    version: int
    escalate: int
    state: str
    action_hint: str


def _hint(task: str) -> str:
    if task.startswith("reconcile"):
        return "核对最近成功时间和差异明细，修复来源后再按原账期复核。"
    if task in ("shred-content", "archive-usage", "anchor-audit"):
        return "检查存储可达性与保全状态，交由审计负责人核查执行证据。"
    if task.startswith("send-"):
        return "检查发送回执、服务配额与限流，排除重复投递后再恢复。"
    return "对照任务历史和服务检查定位首个异常，确认依赖恢复后等待下次上报。"


@router.get("/incidents")
async def incidents(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[Incident]:
    await require(request, session, principal, None, "maintenance", "read")
    visible = [
        t
        for t in run_center.TASKS
        if run_center.visible(t, request.app.state.settings.internal_control_enabled)
    ]
    records = (
        await session.execute(
            text("""
        SELECT i.*,coalesce(r.escalate,3) AS escalate FROM operation_incident i
        LEFT JOIN incident_rule r USING(task)
        WHERE i.task = ANY(CAST(:visible AS text[]))
        ORDER BY i.recovered_at IS NULL DESC,
          coalesce(i.recovered_at, i.last_at) DESC,i.id DESC LIMIT 100
    """),
            {"visible": visible},
        )
    ).mappings()
    now = datetime.now(UTC)
    items = []
    for row in records:
        state = (
            "已恢复"
            if row.recovered_at
            else "静默中"
            if row.muted_until and row.muted_until > now
            else "严重"
            if row.occurrences >= row.escalate
            else "警告"
        )
        items.append(
            Incident(
                **dict(row),
                state=state,
                label=run_center.TASKS[row.task].label,
                action_hint=_hint(row.task),
            )
        )
    return items


class IncidentAction(BaseModel, extra="forbid"):
    version: int = Field(gt=0)
    action: Literal["ack", "mute", "resume", "threshold"]
    note: str = Field(min_length=1, max_length=240, pattern=r"\S")
    value: int | None = Field(None, ge=1, le=1440)


@router.post("/incidents/{incident_id}")
async def handle_incident(
    incident_id: int,
    body: IncidentAction,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> dict[str, int]:
    for permission in ("read", "retry"):
        await require(request, session, principal, None, "maintenance", permission)
    current = (
        (
            await session.execute(
                text("SELECT * FROM operation_incident WHERE id=:id FOR UPDATE"),
                {"id": incident_id},
            )
        )
        .mappings()
        .first()
    )
    if not current or not run_center.visible(
        current.task, request.app.state.settings.internal_control_enabled
    ):
        raise HTTPException(404, "事件不存在")
    if current.recovered_at or body.version != current.version:
        raise HTTPException(409, "任务上报或处置状态已变化，请刷新")
    changes = {"id": incident_id, "actor": actor.subject, "value": body.value}
    if body.action == "threshold":
        if not body.value or body.value > 100:
            raise HTTPException(422, "严重阈值应为 1 至 100 次")
        await session.execute(
            text("""INSERT INTO incident_rule(task,escalate) VALUES(:task,:value)
        ON CONFLICT(task) DO UPDATE SET escalate=EXCLUDED.escalate"""),
            {"task": current.task, "value": body.value},
        )
    elif body.action == "ack":
        if current.owner:
            raise HTTPException(409, "事件已有人认领")
        await session.execute(
            text("UPDATE operation_incident SET owner=:actor,acknowledged_at=now() WHERE id=:id"),
            changes,
        )
    elif body.action == "mute":
        if not body.value:
            raise HTTPException(422, "请选择静默时长")
        await session.execute(
            text(
                "UPDATE operation_incident SET muted_until=now()+"
                "make_interval(mins=>CAST(:value AS integer)) WHERE id=:id"
            ),
            changes,
        )
    else:
        await session.execute(
            text("UPDATE operation_incident SET muted_until=NULL WHERE id=:id"), changes
        )
    await session.execute(
        text("UPDATE operation_incident SET version=version+1 WHERE id=:id"), changes
    )
    await audit.append(
        session,
        actor,
        "incident." + body.action,
        "incident",
        str(incident_id),
        after={"task": current.task, "value": body.value, "version": current.version + 1},
        note=body.note.strip(),
    )
    await session.commit()
    return {"version": current.version + 1}
