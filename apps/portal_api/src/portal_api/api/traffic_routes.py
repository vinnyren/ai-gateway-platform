"""从独立追踪流读取请求和尝试。过滤命中任一尝试时保留同一范围内的完整链。"""

import csv
import io
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.insight_routes import InsightFilters, _cell
from portal_api.auth import STAFF_REALM

router = APIRouter(prefix="/api/v1/insights")


class TrafficFilters(InsightFilters):
    scope: Literal["department", "customer_org"] | None = None


class Attempt(BaseModel):
    sequence: int
    channel: str
    target: str
    version: str
    stage: str
    error: str
    ok: bool
    duration: int | None


class Chain(BaseModel):
    ref: str
    model: str
    at_ms: int
    stage: str
    error: str
    ok: bool | None
    scope: str
    steps: list[Attempt]


class Traffic(BaseModel):
    requests: int
    request_ok: int
    attempts: int
    attempt_ok: int
    rejected: int
    recovered: int
    updated_ms: int | None
    recent: list[Chain]


_WINDOW = """ occurred_at >= toDateTime({start:Date},{tz:String})
 AND occurred_at < toDateTime({end:Date},{tz:String}) AND occurred_at <= now64(3) """
_KEY = "(principal_kind,principal_id,request_id)"
_SUMMARY = """
SELECT countIf(kind='request') AS requests, countIf(kind='request' AND succeeded) AS request_ok,
countIf(kind='attempt') AS attempts, countIf(kind='attempt' AND succeeded) AS attempt_ok,
countIf(kind='request' AND sequence=0 AND NOT succeeded) AS rejected,
countIf(kind='request' AND sequence>1 AND succeeded) AS recovered,
maxOrNull(toUnixTimestamp64Milli(ingested_at)) AS updated_ms
"""
_CHAINS = """
SELECT
 substring(lower(hex(SHA256(toString((principal_kind,principal_id,request_id))))),1,32) AS ref,
argMax(model,occurred_at) AS alias, toUnixTimestamp64Milli(max(occurred_at)) AS at_ms,
argMaxIf(stage,occurred_at,kind='request') AS final_stage,
argMaxIf(error_code,occurred_at,kind='request') AS final_error,
argMaxOrNullIf(succeeded,occurred_at,kind='request') AS ok,
principal_kind AS scope,
arraySort(t -> t.1,groupArrayIf((sequence,channel_id,target_model,upstream_version,stage,error_code,
 succeeded,duration_ms),kind='attempt')) AS steps
"""


async def _traffic(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    filters: TrafficFilters,
    export: bool,
) -> Traffic:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "observability", "read")
    if (
        not 1 <= (filters.end - filters.start).days <= 31
        or filters.start.year < 1971
        or filters.end.year > 2105
    ):
        raise HTTPException(422, "请选择连续 1 至 31 天")
    ch: ClickHouse | None = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(503, "未配置追踪存储")
    params = {
        "tz": request.app.state.settings.report_timezone,
        "start": filters.start.isoformat(),
        "end": filters.end.isoformat(),
    }
    source = " FROM request_trace FINAL WHERE " + _WINDOW
    if filters.scope:
        source += " AND principal_kind={scope:String}"
        params["scope"] = filters.scope
    matches = ""
    for field in ("model", "channel_id"):
        value = getattr(filters, field)
        if value:
            matches += f" AND {field}={{{field}:String}}"
            params[field] = value
    if matches:
        source += f" AND {_KEY} IN (SELECT {_KEY} {source} {matches})"
    try:
        counts = await ch.query(_SUMMARY + source, params)
        limit = 1001 if export else 20
        recent = await ch.query(
            _CHAINS + source + f" GROUP BY {_KEY} ORDER BY at_ms DESC,ref LIMIT {limit}", params
        )
    except (ClickHouseError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "暂时无法读取请求记录") from exc
    if len(recent) > 1000:
        raise HTTPException(422, "导出超过 1,000 条请求，请缩小筛选范围")
    chains = []
    for row in recent:
        steps = [
            Attempt.model_validate(dict(zip(Attempt.model_fields, values, strict=True)))
            for values in row.pop("steps")
        ]
        chains.append(
            Chain(
                model=row.pop("alias"),
                stage=row.pop("final_stage"),
                error=row.pop("final_error"),
                steps=steps,
                **row,
            )
        )
    result = Traffic(recent=chains, **counts[0])
    await audit.append(
        session,
        actor,
        "observability.traffic_export" if export else "observability.traffic_read",
        "request_trace",
        "platform",
        after={
            "start": filters.start,
            "end": filters.end,
            "scope": filters.scope,
            "rows": len(chains),
            "by_channel": bool(filters.channel_id),
            "by_model": bool(filters.model),
        },
    )
    await session.commit()
    return result


@router.get("/traffic")
async def traffic(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    filters: Annotated[TrafficFilters, Query()],
    response: Response,
) -> Traffic:
    response.headers["Cache-Control"] = "no-store"
    return await _traffic(request, session, principal, actor, filters, False)


@router.get("/traffic.csv")
async def export_traffic(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    filters: Annotated[TrafficFilters, Query()],
) -> Response:
    data = await _traffic(request, session, principal, actor, filters, True)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "请求摘要",
            "结束时间戳(ms)",
            "范围",
            "模型",
            "最终阶段",
            "最终结果",
            "错误",
            "尝试顺序",
            "渠道",
            "目标",
            "版本",
            "阶段",
            "尝试错误",
            "成功",
            "耗时(ms)",
        ]
    )
    for chain in data.recent:
        steps: list[Attempt | None] = [*chain.steps] if chain.steps else [None]
        for step in steps:
            row = [
                chain.ref,
                chain.at_ms,
                chain.scope,
                chain.model,
                chain.stage,
                chain.ok,
                chain.error,
                *(step.model_dump().values() if step else [None] * 8),
            ]
            writer.writerow([_cell(v) if isinstance(v, str) else v for v in row])
    return Response(
        "\ufeff" + buf.getvalue(),
        media_type="text/csv",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="traffic.csv"',
        },
    )
