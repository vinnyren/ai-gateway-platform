"""成本分摊报表 API（方案 5.15）：JSON 查询与 CSV 导出。

区间用 month=YYYY-MM，或 start/end（end 不含）；日期按报表时区（与 portal_worker 一致）切分。
不带 department_id 时为全公司报表，只有平台角色可看；带 department_id 时部门管理员也可看本部门。
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import String, cast, func, select, text

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit, budget_guard, cost_inbox, cost_report, showback
from portal_api.api.deps import INTERNAL_CONTROL, ActorDep, PrincipalDep, SessionDep, require
from portal_api.authz import departments_allowing
from portal_api.budget_spend import PeriodSpend, period_spend
from portal_api.cost_report import CostReport, Dimension
from portal_api.models import AuditLog, BudgetPeriod, Department

router = APIRouter(prefix="/api/v1/reports")

PERMISSION = ("cost_report", "read")


class CostDepartmentOut(BaseModel):
    id: uuid.UUID
    name: str


@router.get("/departments", dependencies=INTERNAL_CONTROL)
async def cost_departments(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[CostDepartmentOut]:
    """仅返回可查看成本的部门，不假设组织目录与报表的授权完全一致。"""
    visible = await departments_allowing(
        session, request.app.state.enforcer, principal, *PERMISSION
    )
    query = select(Department.id, Department.name).order_by(Department.name)
    if visible is not None:
        query = query.where(Department.id.in_(visible))
    return [CostDepartmentOut(id=key, name=name) for key, name in await session.execute(query)]


class CostRowOut(BaseModel):
    key: str
    label: str
    calls: int
    failed_calls: int
    input_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cost_micros: int
    cost_missing_calls: int
    cost_unknown_calls: int
    cost_yuan: str


class CostReportOut(BaseModel):
    start: date
    end: date
    timezone: str
    group_by: Dimension
    department_id: uuid.UUID | None
    computed_at: datetime | None
    rows: list[CostRowOut]
    total: CostRowOut


def _row(row: cost_report.CostRow) -> CostRowOut:
    return CostRowOut(**vars(row), cost_yuan=cost_report.yuan(row.cost_micros))


def _range(month: str | None, start: date | None, end: date | None) -> tuple[date, date]:
    if month is not None:
        if start is not None or end is not None:
            raise HTTPException(422, "give either month or start/end")
        try:
            first = datetime.strptime(month, "%Y-%m").date()
            nxt = date(first.year + first.month // 12, first.month % 12 + 1, 1)
        except ValueError as exc:
            raise HTTPException(422, "month must be YYYY-MM") from exc
        return first, nxt
    if start is None or end is None:
        raise HTTPException(422, "give month or both start and end")
    return start, end


async def _report(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    month: str | None,
    start: date | None,
    end: date | None,
    group_by: Dimension,
    department_id: uuid.UUID | None,
) -> CostReport:
    if department_id is not None and await session.get(Department, department_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    await require(request, session, principal, department_id, *PERMISSION)
    since, until = _range(month, start, end)
    ch: ClickHouse | None = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "usage store not configured")
    try:
        return await cost_report.department_costs(
            ch, session, since, until, group_by, department_id
        )
    except cost_report.ReportError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ClickHouseError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "usage store error") from exc


async def _log_access(
    session: SessionDep, actor: ActorDep, report: CostReport, action: str
) -> None:
    await audit.append(
        session,
        actor,
        action,
        "cost_report",
        str(report.department_id or "all"),
        after={
            "start": report.start.isoformat(),
            "end": report.end.isoformat(),
            "group_by": report.group_by.value,
            "rows": len(report.rows),
        },
    )
    await session.commit()


Month = Annotated[str | None, Query(description="YYYY-MM，与 start/end 二选一")]
Start = Annotated[date | None, Query(description="起始日（含）")]
End = Annotated[date | None, Query(description="结束日（不含）")]
GroupBy = Annotated[Dimension, Query()]
DepartmentId = Annotated[uuid.UUID | None, Query()]


@router.get("/department-costs", response_model=CostReportOut, dependencies=INTERNAL_CONTROL)
async def department_costs(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    month: Month = None,
    start: Start = None,
    end: End = None,
    group_by: GroupBy = Dimension.DEPARTMENT,
    department_id: DepartmentId = None,
) -> dict[str, Any]:
    report = await _report(request, session, principal, month, start, end, group_by, department_id)
    await _log_access(session, actor, report, "cost_report.read")
    return {
        "start": report.start,
        "end": report.end,
        "timezone": request.app.state.settings.report_timezone,
        "group_by": report.group_by,
        "department_id": report.department_id,
        "computed_at": report.computed_at,
        "rows": [_row(r) for r in report.rows],
        "total": _row(report.total),
    }


@router.get("/department-costs.csv", response_class=Response, dependencies=INTERNAL_CONTROL)
async def department_costs_csv(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    month: Month = None,
    start: Start = None,
    end: End = None,
    group_by: GroupBy = Dimension.DEPARTMENT,
    department_id: DepartmentId = None,
) -> Response:
    report = await _report(request, session, principal, month, start, end, group_by, department_id)
    await _log_access(session, actor, report, "cost_report.export")
    scope = str(department_id) if department_id else "all"
    filename = f"department-costs_{scope}_{report.start}_{report.end}_{group_by}.csv"
    return Response(
        cost_report.to_csv(report),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class BudgetCheckOut(BaseModel):
    id: int
    department_id: uuid.UUID
    name: str
    period: BudgetPeriod
    start: date
    through: date
    usage: PeriodSpend
    suspended: bool
    resolved: bool
    note: str | None


class BudgetCheckIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000, pattern=r"\S")


def _check(row: AuditLog, department: Department) -> BudgetCheckOut:
    return BudgetCheckOut.model_validate(
        {
            **(row.after or {}),
            "id": row.id,
            "name": department.name,
            "suspended": department.budget_suspended,
            "resolved": row.action == budget_guard.CLOSED,
            "note": row.note or (row.after or {}).get("last_note"),
        }
    )


@router.get("/budget-checks", dependencies=INTERNAL_CONTROL)
async def budget_checks(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> list[BudgetCheckOut]:
    await require(request, session, principal, None, *PERMISSION)
    latest = (
        select(func.max(AuditLog.id))
        .where(AuditLog.resource_type == budget_guard.CHECK_TYPE)
        .group_by(AuditLog.resource_id)
    )
    rows = await session.execute(
        select(AuditLog, Department)
        .join(
            Department, cast(Department.id, String) == AuditLog.after["department_id"].as_string()
        )
        .where(AuditLog.id.in_(latest), AuditLog.action != budget_guard.CLOSED)
        .order_by(Department.budget_suspended.desc(), AuditLog.id.desc())
    )
    checks = [_check(row, department) for row, department in rows]
    await audit.append(
        session, actor, "budget_checks.read", "cost_report", "all", after={"rows": len(checks)}
    )
    await session.commit()
    return checks


@router.post("/budget-checks/{check_id}/verify", dependencies=INTERNAL_CONTROL)
async def verify_budget_check(
    check_id: int,
    body: BudgetCheckIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> BudgetCheckOut:
    """重读任务对应账期的汇总。补齐后才关闭任务，停用与解封仍由预算任务执行。"""
    await require(request, session, principal, None, *PERMISSION)
    await require(request, session, principal, None, "budget", "approve")
    row = await session.get(AuditLog, check_id)
    if row is None or row.resource_type != budget_guard.CHECK_TYPE or not row.after:
        raise HTTPException(404, "核查任务不存在")
    department = await session.get(
        Department, uuid.UUID(str(row.after["department_id"])), with_for_update=True
    )
    latest = await budget_guard.latest_check(session, row.resource_id)
    if department is None or latest != row or row.action == budget_guard.CLOSED:
        raise HTTPException(409, "核查任务已更新，请刷新后重试")
    check = _check(row, department)
    ch = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(503, "未配置用量库")
    try:
        amounts = await period_spend(
            ch,
            [(check.department_id, check.start)],
            check.through,
            request.app.state.settings.report_timezone,
        )
    except ClickHouseError as exc:
        raise HTTPException(503, "无法读取用量库") from exc
    saved = await budget_guard.track_check(
        session,
        department,
        amounts[department.id],
        check.start,
        check.through,
        period=check.period,
        actor=actor,
        note=body.note.strip(),
    )
    assert saved is not None
    result = _check(saved, department)
    await session.commit()
    return result


@router.get("/showback", dependencies=INTERNAL_CONTROL)
async def cost_summary(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    anchor: date,
    cadence: Literal["month", "week"],
    department_id: DepartmentId = None,
    discount: Annotated[int, Query(ge=1, le=99)] = 20,
) -> showback.Showback:
    if not 2001 <= anchor.year <= 2098:
        raise HTTPException(422, "超出报表区间")
    previous, start, end = showback.periods(anchor, cadence)

    async def read(dim: Dimension, before: bool = False) -> CostReport:
        return await _report(
            request,
            session,
            principal,
            None,
            previous if before else start,
            start if before else end,
            dim,
            department_id,
        )

    timezone = request.app.state.settings.report_timezone
    projects = await read(Dimension.PROJECT)
    report = await showback.analyze(
        session,
        await read(Dimension.PROJECT, True),
        projects,
        await read(Dimension.MODEL),
        await read(Dimension.TOKEN),
        discount=discount,
        timezone=timezone,
        today=datetime.now(ZoneInfo(timezone)).date(),
    )
    await _log_access(session, actor, projects, "cost_report.showback")
    return report


@router.get("/cost-inbox/{department_id}/{cadence}", dependencies=INTERNAL_CONTROL)
async def get_inbox(
    department_id: uuid.UUID,
    cadence: cost_inbox.Cadence,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> cost_inbox.Inbox:
    await require(request, session, principal, department_id, *PERMISSION)
    inbox = await cost_inbox.read(session, cost_inbox.identity(actor, department_id, cadence))
    if inbox.report:
        await audit.append(
            session,
            actor,
            "cost_report.inbox",
            "department",
            str(department_id),
            after={"cadence": cadence, "period": inbox.report.start.isoformat()},
        )
        await session.commit()
    return inbox


class SubscriptionChange(BaseModel):
    enabled: bool


@router.put("/cost-inbox/{department_id}/{cadence}", dependencies=INTERNAL_CONTROL)
async def update_inbox(
    department_id: uuid.UUID,
    cadence: cost_inbox.Cadence,
    body: SubscriptionChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> cost_inbox.Inbox:
    await require(request, session, principal, department_id, *PERMISSION)
    if not await session.get(Department, department_id):
        raise HTTPException(404, "部门不存在")
    key = cost_inbox.identity(actor, department_id, cadence)
    if body.enabled:
        zone = request.app.state.settings.report_timezone
        today = datetime.now(ZoneInfo(zone)).date()
        ch = request.app.state.clickhouse
        if not ch:
            raise HTTPException(503, "用量库暂不可用")
        await session.execute(
            text("""INSERT INTO cost_inbox(department_id,realm,subject,cadence,due)
            VALUES(:dept,:realm,:who,:cadence,:today) ON CONFLICT DO NOTHING"""),
            {**key, "today": today},
        )
        inbox = await cost_inbox.read(session, key)
        if not inbox.due or inbox.due <= today:
            try:
                await cost_inbox.produce(session, ch, department_id, cadence, today, zone)
            except ClickHouseError as exc:
                raise HTTPException(503, "汇总暂不可用，请稍后重试") from exc
    else:
        await session.execute(text("DELETE FROM cost_inbox WHERE " + cost_inbox.SCOPE), key)
    await audit.append(
        session,
        actor,
        "cost_report.subscribe",
        "department",
        str(department_id),
        after={"cadence": cadence, "enabled": body.enabled},
    )
    result = await cost_inbox.read(session, key)
    await session.commit()
    return result


class CostCall(BaseModel):
    call_ref: str
    at_ms: int
    model: str
    succeeded: bool
    cost_micros: int | None
    cache_read: int


class CostPage(BaseModel):
    calls: list[CostCall]
    count: int
    known_yuan: str


@router.get("/showback/calls", dependencies=INTERNAL_CONTROL)
async def showback_calls(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    start: date,
    end: date,
    department_id: DepartmentId = None,
    dimension: Literal["all", "project", "model"] = "all",
    key: Annotated[str, Query(max_length=256)] = "",
    page: Annotated[int, Query(ge=1, le=1000000)] = 1,
) -> CostPage:
    """逐次查验当下的报表权限。仅返回脱敏调用摘要，不返回员工或令牌。"""
    from portal_api.api.insight_routes import InsightFilters, personal_scope

    await require(request, session, principal, department_id, *PERMISSION)
    if not 2000 <= start.year <= 2098 or not 1 <= (end - start).days <= 31:
        raise HTTPException(422, "请选择 1 至 31 天的报表区间")
    if (dimension == "all" and key) or (dimension == "model" and not key):
        raise HTTPException(422, "请选择有效的下钻维度")
    ch: ClickHouse | None = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(503, "明细存储暂不可用")
    params = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "tz": request.app.state.settings.report_timezone,
        "offset": str((page - 1) * 50),
    }
    where = await personal_scope(
        request, session, principal, InsightFilters(start=start, end=end), params
    )
    if department_id:
        params["org"] = str(department_id)
        where += " AND principal_id={org:String}"
    if dimension != "all":
        params["key"] = key
        where += (
            " AND project_id={key:String}" if dimension == "project" else " AND model={key:String}"
        )
    try:
        rows = await ch.query(
            """
            SELECT substring(lower(hex(SHA256(call_id))),1,16) AS call_ref,
            toUnixTimestamp64Milli(occurred_at) AS at_ms, model, succeeded,
            if(cost_reported,cost_micros,NULL) AS known,cache_read_tokens AS cache_read,
            count() OVER() AS records,sumIf(cost_micros,cost_reported) OVER() AS total
            FROM usage_event FINAL WHERE principal_kind='department'
            AND occurred_at>=toDateTime({start:Date},{tz:String})
            AND occurred_at<toDateTime({end:Date},{tz:String})
        """
            + where
            + " ORDER BY occurred_at DESC,call_id DESC LIMIT 50 OFFSET {offset:UInt64}",
            params,
        )
    except ClickHouseError as exc:
        raise HTTPException(503, "读取调用明细失败") from exc
    if page > 1 and not rows:
        raise HTTPException(404, "此页已无明细，请重新打开报表")
    await audit.append(
        session,
        actor,
        "cost_report.calls",
        "cost_report",
        str(department_id or "all"),
        after={
            "start": str(start),
            "end": str(end),
            "dimension": dimension,
            "page": page,
            "rows": len(rows),
        },
    )
    await session.commit()
    return CostPage(
        calls=[CostCall(**r, cost_micros=r["known"]) for r in rows],
        count=rows[0]["records"] if rows else 0,
        known_yuan=cost_report.yuan(int(rows[0]["total"]) if rows else 0),
    )
