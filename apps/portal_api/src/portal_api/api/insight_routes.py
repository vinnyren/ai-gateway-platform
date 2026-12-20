"""模型用量观测。仅统计在线用量明细，成功率不含没有计量事件的请求。

按平台权限取数，JSON 和 CSV 共用同一次聚合的口径。明细只取定位调用所需元数据，
不访问内容留存库、令牌、上游密钥或调用者身份。每次成功读取和导出均留审计记录。
"""

import csv
import io
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit, internal_models
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.cost_report import yuan

router = APIRouter(prefix="/api/v1")


class InsightFilters(BaseModel):
    start: date = Field(description="报表时区起始日（含）")
    end: date = Field(description="结束日（不含），最多 31 天")
    model: str | None = Field(default=None, max_length=256)
    channel_id: str | None = Field(default=None, max_length=256)
    personal_only: bool = Field(default=False, description="仅统计授权个人套餐的实测用量")


class InsightMetrics(BaseModel):
    calls: int = 0
    failed_calls: int = 0
    estimated_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    cost_micros: int = 0
    cost_samples: int = 0
    duration_samples: int = 0
    duration_p95_ms: float | None = None
    first_byte_samples: int = 0
    first_byte_p95_ms: float | None = None
    speed_samples: int = 0
    output_per_second: float | None = None


class InsightDay(InsightMetrics):
    day: date


class InsightRow(InsightMetrics):
    model: str
    channel_id: str


class InsightCall(BaseModel):
    call_ref: str
    occurred_at: datetime
    model: str
    channel_id: str
    succeeded: bool
    total_tokens: int
    cost_micros: int | None
    duration_ms: int | None
    first_byte_ms: int | None


class InsightReport(BaseModel):
    start: date
    end: date
    timezone: str
    total: InsightMetrics
    series: list[InsightDay]
    rows: list[InsightRow]
    recent: list[InsightCall]


# FINAL 沿用结算去重键。分位数直接对各组样本计算，不能将每日分位数平均。
_SOURCE = """
FROM usage_event FINAL
WHERE occurred_at >= toDateTime({start:Date}, {tz:String})
  AND occurred_at < toDateTime({end:Date}, {tz:String})
"""
_AGGREGATE = """
SELECT toDate(occurred_at, {tz:String}) AS day, model, channel_id,
    grouping(day) AS whole_period, grouping(model) AS all_models,
    count() AS calls, countIf(NOT succeeded) AS failed_calls,
    countIf(usage_source = 'estimated') AS estimated_calls,
    sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens,
    sum(cache_read_tokens) AS cache_read_tokens, sum(cache_write_tokens) AS cache_write_tokens,
    sum(reasoning_tokens) AS reasoning_tokens,
    sum(cost_micros) AS cost_micros, countIf(cost_reported) AS cost_samples,
    count(duration_ms) AS duration_samples, count(first_byte_ms) AS first_byte_samples,
    countIf(succeeded AND duration_ms > first_byte_ms AND usage_event.output_tokens > 1)
        AS speed_samples,
    round(sumIf(toInt64(usage_event.output_tokens)-1,
        succeeded AND duration_ms>first_byte_ms AND usage_event.output_tokens>1) * 1000.0
        / nullIf(sumIf(toInt64(duration_ms)-first_byte_ms,
          succeeded AND duration_ms>first_byte_ms AND usage_event.output_tokens>1),0),2)
        AS output_per_second,
    round(quantileTDigest(0.95)(duration_ms), 1) AS duration_p95_ms,
    round(quantileTDigest(0.95)(first_byte_ms), 1) AS first_byte_p95_ms
"""
_GROUPS = """
GROUP BY GROUPING SETS ((), (day), (model, channel_id))
ORDER BY calls DESC, model, channel_id
LIMIT 5033
"""
_RECENT = """
SELECT substring(lower(hex(SHA256(call_id))), 1, 16) AS call_ref,
    toUnixTimestamp64Milli(occurred_at) AS at_ms, model, channel_id, succeeded,
    input_tokens + output_tokens + cache_read_tokens + cache_write_tokens
        + reasoning_tokens AS total_tokens,
    if(cost_reported, cost_micros, NULL) AS known_cost, duration_ms, first_byte_ms
"""


async def personal_scope(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    filters: InsightFilters,
    params: dict[str, str],
) -> str:
    identity = getattr(request.app.state, "live_identity", None)
    if not filters.personal_only:
        if identity and not await internal_models.visible(request, session, principal):
            params["private_token"] = identity["token_id"]
            return " AND token_id!={private_token:String}"
        return ""
    await require(request, session, principal, None, "personal_plan", "read")
    if not identity or not request.app.state.settings.internal_control_enabled:
        raise HTTPException(403, "未启用个人套餐")
    params["personal_dept"] = identity["principal_id"]
    params["private_token"] = identity["token_id"]
    return (
        " AND principal_kind='department' AND principal_id={personal_dept:String}"
        " AND token_id={private_token:String}"
    )


async def _report(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    filters: InsightFilters,
    *,
    export: bool,
) -> InsightReport:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "forbidden")
    await require(request, session, principal, None, "observability", "read")
    days = (filters.end - filters.start).days
    if not 1 <= days <= 31 or filters.start.year < 1971 or filters.end.year > 2105:
        raise HTTPException(422, "请选择 1971 至 2105 年内连续 1 至 31 天")
    ch: ClickHouse | None = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(503, "尚未配置用量存储")
    tz = request.app.state.settings.report_timezone
    params = {"tz": tz, "start": filters.start.isoformat(), "end": filters.end.isoformat()}
    source = _SOURCE + await personal_scope(request, session, principal, filters, params)
    if filters.model is not None:
        source += " AND model = {model:String}"
        params["model"] = filters.model
    if filters.channel_id is not None:
        source += " AND channel_id = {channel_id:String}"
        params["channel_id"] = filters.channel_id
    try:
        groups = await ch.query(_AGGREGATE + source + _GROUPS, params)
        # 总计 1 行、逐日最多 31 行、分组上限 5000 行。拒绝悄悄截断导出或总数。
        if sum(1 for g in groups if not g["all_models"]) > 5000 or len(groups) > 5032:
            raise HTTPException(422, "模型与渠道组合过多，请缩小查询范围")
        calls = (
            []
            if export
            else await ch.query(
                _RECENT + source + " ORDER BY occurred_at DESC, call_id DESC LIMIT 20", params
            )
        )
    except (ClickHouseError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "无法读取用量，请稍后重试") from exc

    total = InsightMetrics()
    daily: dict[date, InsightDay] = {}
    rows: list[InsightRow] = []
    for group in groups:
        if not group["whole_period"]:
            point = InsightDay.model_validate(group)
            daily[point.day] = point
        elif group["all_models"]:
            total = InsightMetrics.model_validate(group)
        else:
            rows.append(InsightRow.model_validate(group))
    series = []
    for n in range(days):
        day = filters.start + timedelta(days=n)
        series.append(daily.get(day) or InsightDay(day=day))
    recent = [
        InsightCall(
            **call,
            occurred_at=datetime.fromtimestamp(call["at_ms"] / 1000, UTC),
            cost_micros=call["known_cost"],
        )
        for call in calls
    ]
    await audit.append(
        session,
        actor,
        "observability.export" if export else "observability.read",
        "usage_event",
        "platform",
        after={
            "start": filters.start,
            "end": filters.end,
            "timezone": tz,
            "calls": total.calls,
            "groups": len(rows),
            "recent": len(recent),
            "by_model": filters.model is not None,
            "by_channel": filters.channel_id is not None,
        },
    )
    await session.commit()
    return InsightReport(
        start=filters.start,
        end=filters.end,
        timezone=tz,
        total=total,
        series=series,
        rows=rows,
        recent=recent,
    )


@router.get("/insights")
async def model_insights(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    filters: Annotated[InsightFilters, Query()],
    response: Response,
) -> InsightReport:
    response.headers["Cache-Control"] = "no-store"
    return await _report(request, session, principal, actor, filters, export=False)


def _cell(value: str) -> str:
    # 模型和渠道名称由管理员配置，防止电子表格执行公式。
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def _csv(report: InsightReport) -> str:
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "模型",
            "渠道 ID",
            "调用",
            "失败",
            "估算用量调用",
            "输入 Token",
            "输出 Token",
            "缓存读 Token",
            "缓存写 Token",
            "推理 Token",
            "成本(元)",
            "成本样本",
            "耗时 P95(ms)",
            "耗时样本",
            "流式首包 P95(ms)",
            "首包样本",
        ]
    )
    for row in [*report.rows, report.total]:
        identity = (
            [_cell(row.model), _cell(row.channel_id)]
            if isinstance(row, InsightRow)
            else ["合计", ""]
        )
        writer.writerow(
            [
                *identity,
                row.calls,
                row.failed_calls,
                row.estimated_calls,
                row.input_tokens,
                row.output_tokens,
                row.cache_read_tokens,
                row.cache_write_tokens,
                row.reasoning_tokens,
                yuan(row.cost_micros) if row.cost_samples else None,
                row.cost_samples,
                row.duration_p95_ms,
                row.duration_samples,
                row.first_byte_p95_ms,
                row.first_byte_samples,
            ]
        )
    return buf.getvalue()


@router.get("/insights.csv", response_class=Response)
async def export_model_insights(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    filters: Annotated[InsightFilters, Query()],
) -> Response:
    report = await _report(request, session, principal, actor, filters, export=True)
    filename = f"insights-{report.start}-{report.end}.csv"
    return Response(
        _csv(report),
        media_type="text/csv; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )
