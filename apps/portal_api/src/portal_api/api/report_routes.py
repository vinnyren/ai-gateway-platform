"""成本分摊报表 API（方案 5.15）：JSON 查询与 CSV 导出。

区间用 month=YYYY-MM，或 start/end（end 不含）；日期按报表时区（与 portal_worker 一致）切分。
不带 department_id 时为全公司报表，只有平台角色可看；带 department_id 时部门管理员也可看本部门。
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import select

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit, cost_report
from portal_api.api.deps import INTERNAL_CONTROL, ActorDep, PrincipalDep, SessionDep, require
from portal_api.authz import departments_allowing
from portal_api.cost_report import CostReport, Dimension
from portal_api.models import Department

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
