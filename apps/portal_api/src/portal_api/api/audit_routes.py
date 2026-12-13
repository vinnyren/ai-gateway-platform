"""审计日志检索与一键校验（方案 5.11）。审计员与平台超管可用（audit:read）。

检索按 id 倒序分页（游标 before_id），过滤条件全部可选、相互为「且」：
操作者、动作（精确或以 `.` 结尾的前缀，如 `token.`）、资源类型与 id、时间区间。
"""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select

from portal_api import audit
from portal_api.api.deps import PrincipalDep, SessionDep, require
from portal_api.api.schemas import AnchorReportOut, ChainReportOut
from portal_api.audit_anchor import AnchorStore, check_anchors
from portal_api.models import AuditLog

router = APIRouter(prefix="/api/v1/audit")

MAX_LIMIT = 500


class AuditEventOut(BaseModel):
    id: int
    occurred_at: datetime
    actor: str
    realm: str
    action: str
    resource_type: str
    resource_id: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    request_id: str | None
    note: str | None
    hash: str


class AuditPageOut(BaseModel):
    items: list[AuditEventOut]
    next_before_id: int | None  # 为空表示没有更早的记录


@router.get("/events", response_model=AuditPageOut)
async def search_events(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: str | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    start: Annotated[datetime | None, Query(description="含，ISO 8601 带时区")] = None,
    end: Annotated[datetime | None, Query(description="不含")] = None,
    before_id: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 100,
) -> AuditPageOut:
    await require(request, session, principal, None, "audit", "read")
    for value in (start, end):
        if value is not None and value.tzinfo is None:
            raise HTTPException(422, "start/end need a timezone")
    query = select(AuditLog)
    if actor is not None:
        query = query.where(AuditLog.actor == actor)
    if action is not None:
        if action.endswith("."):
            escaped = action.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            query = query.where(AuditLog.action.like(escaped + "%", escape="\\"))
        else:
            query = query.where(AuditLog.action == action)
    if resource_type is not None:
        query = query.where(AuditLog.resource_type == resource_type)
    if resource_id is not None:
        query = query.where(AuditLog.resource_id == resource_id)
    if start is not None:
        query = query.where(AuditLog.occurred_at >= start)
    if end is not None:
        query = query.where(AuditLog.occurred_at < end)
    if before_id is not None:
        query = query.where(AuditLog.id < before_id)
    rows = (await session.scalars(query.order_by(AuditLog.id.desc()).limit(limit + 1))).all()
    items = [AuditEventOut.model_validate(r, from_attributes=True) for r in rows[:limit]]
    return AuditPageOut(items=items, next_before_id=items[-1].id if len(rows) > limit else None)


@router.get("/verify", response_model=ChainReportOut)
async def verify_chain(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> ChainReportOut:
    """复算整条链；配置了锚点存储时再核对每个每日锚点（防止整链被重写）。"""
    await require(request, session, principal, None, "audit", "read")
    report = await audit.verify_chain(session)
    anchors_out = None
    store: AnchorStore | None = request.app.state.anchors
    if store is not None:
        anchors = await check_anchors(session, store)
        anchors_out = AnchorReportOut(
            ok=anchors.ok,
            checked=anchors.checked,
            latest_key=anchors.latest.key if anchors.latest else None,
            latest_tail_id=anchors.latest.tail_id if anchors.latest else None,
            problems=anchors.problems,
        )
    return ChainReportOut(
        ok=report.ok and (anchors_out is None or anchors_out.ok),
        checked=report.checked,
        first_bad_id=report.first_bad_id,
        tail_hash=report.tail_hash,
        anchors=anchors_out,
    )
