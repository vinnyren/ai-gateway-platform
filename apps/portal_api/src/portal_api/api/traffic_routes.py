"""从独立追踪流读取请求和尝试。过滤命中任一尝试时保留同一范围内的完整链。"""

import asyncio
import csv
import io
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import distinct_on

from gw_contracts import valkey
from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from gw_contracts.cost_routing import COST_PREFIX, CostDecision
from portal_api import audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.insight_routes import InsightFilters, _cell, personal_scope
from portal_api.auth import STAFF_REALM
from portal_api.authz import allowed
from portal_api.models import AuditLog

router = APIRouter(prefix="/api/v1/insights")


_REQUEST_ID = (
    r"^([a-f0-9]{32}|"
    r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12})$"
)


class TrafficFilters(InsightFilters):
    chain_ref: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")
    request_id: str | None = Field(None, pattern=_REQUEST_ID)
    error_code: str | None = Field(None, max_length=64)
    upstream_version: str | None = Field(None, max_length=256)
    tenant_ref: str | None = Field(None, pattern=r"^[a-f0-9]{16}$")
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
    cost_decision: CostDecision | None = None
    request_id: str | None = None
    first_byte_ms: int | None = None
    ref: str
    model: str
    at_ms: int
    stage: str
    error: str
    ok: bool | None
    scope: str
    steps: list[Attempt]
    tenant_ref: str
    cost_micros: int | None
    incident: Literal["open", "resolved"] | None = None
    revision: int = 0


class Traffic(BaseModel):
    requests: int
    request_ok: int
    attempts: int
    attempt_ok: int
    rejected: int
    recovered: int
    updated_ms: int | None
    recent: list[Chain]
    p50: int | None
    p95: int | None
    p99: int | None
    duration_samples: int


_WINDOW = """ occurred_at >= toDateTime({start:Date},{tz:String})
 AND occurred_at < toDateTime({end:Date},{tz:String}) AND occurred_at <= now64(3) """
_KEY = "(principal_kind,principal_id,request_id)"
_REF = "substring(lower(hex(SHA256(toString((principal_kind,principal_id,request_id))))),1,32)"
_TENANT = "substring(lower(hex(SHA256(toString((principal_kind,principal_id))))),1,16)"
# 客户使用预扣编号。部门的调用号可能重复，匹配前同时核对归属、渠道、令牌和唯一性。
_COST_KEY = """lower(hex(SHA256(toString((principal_kind,principal_id,token_id,
    if(hold_id!='',concat('hold:',hold_id),toString((model,channel_id,call_id))))))))"""
_SUMMARY = """
SELECT countIf(kind='request') AS requests, countIf(kind='request' AND succeeded) AS request_ok,
countIf(kind='attempt') AS attempts, countIf(kind='attempt' AND succeeded) AS attempt_ok,
countIf(kind='request' AND sequence=0 AND NOT succeeded) AS rejected,
countIf(kind='request' AND sequence>1 AND succeeded) AS recovered,
countIf(kind='request' AND duration_ms IS NOT NULL) AS duration_samples,
quantileTDigestOrNullIf(0.50)(duration_ms,kind='request') AS p50,
quantileTDigestOrNullIf(0.95)(duration_ms,kind='request') AS p95,
quantileTDigestOrNullIf(0.99)(duration_ms,kind='request') AS p99,
maxOrNull(toUnixTimestamp64Milli(ingested_at)) AS updated_ms
"""
_CHAINS = f"""
SELECT {_REF} AS ref, {_TENANT} AS tenant_ref,
if(match(request_id,'{_REQUEST_ID}'),request_id,NULL) AS public_id,
argMaxIf(first_byte_ms,occurred_at,kind='request') AS first_byte_ms,
argMaxIf({_COST_KEY},occurred_at,kind='request') AS cost_ref,
argMax(model,occurred_at) AS alias, toUnixTimestamp64Milli(max(occurred_at)) AS at_ms,
argMaxIf(stage,occurred_at,kind='request') AS final_stage,
argMaxIf(error_code,occurred_at,kind='request') AS final_error,
argMaxOrNullIf(succeeded,occurred_at,kind='request') AS ok,
principal_kind AS scope,
arraySort(t -> t.1,groupArrayIf((sequence,channel_id,target_model,upstream_version,stage,error_code,
 succeeded,duration_ms),kind='attempt')) AS steps
"""


async def _costs(ch: ClickHouse, refs: list[str], params: dict[str, str]) -> dict[str, int]:
    # 只返回双方唯一匹配且有明确成本的记录，避免同号重试重复认领金额。
    sql = f"""
        SELECT fingerprint, amount FROM (
           SELECT {_COST_KEY} AS fingerprint, any(cost_micros) AS amount
           FROM usage_event FINAL WHERE {_WINDOW} AND (hold_id!='' OR call_id!='')
             AND fingerprint IN {{keys:Array(String)}}
           GROUP BY fingerprint HAVING count()=1 AND countIf(cost_reported)=1
        ) AS metered INNER JOIN (
           SELECT {_COST_KEY} AS fingerprint FROM request_trace FINAL
           WHERE {_WINDOW} AND kind='request' AND fingerprint IN {{keys:Array(String)}}
           GROUP BY fingerprint HAVING count()=1
        ) AS traced USING fingerprint"""
    costs = {}
    for i in range(0, len(refs), 64):
        for row in await ch.query(sql, {**params, "keys": refs[i : i + 64]}):
            costs[row["fingerprint"]] = int(row["amount"])
    return costs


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
    roles = await require(request, session, principal, None, "observability", "read")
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
    source += await personal_scope(request, session, principal, filters, params)
    if filters.chain_ref:
        source += " AND " + _REF + "={chain_ref:String}"
        params["chain_ref"] = filters.chain_ref
    if filters.request_id:
        source += " AND request_id={request_id:String}"
        params["request_id"] = filters.request_id
    if filters.tenant_ref:
        source += " AND " + _TENANT + "={tenant_ref:String}"
        params["tenant_ref"] = filters.tenant_ref
    if filters.scope:
        source += " AND principal_kind={scope:String}"
        params["scope"] = filters.scope
    # 渠道钻取定位请求链。错误可能出现在回退之前的其他部署上。
    base = source
    for group in (("model", "channel_id"), ("error_code", "upstream_version")):
        matches = ""
        for field in group:
            value = getattr(filters, field)
            if value:
                matches += f" AND {field}={{{field}:String}}"
                params[field] = value
        if matches:
            source += f" AND {_KEY} IN (SELECT {_KEY} {base} {matches})"
    try:
        counts = await ch.query(_SUMMARY + source, params)
        limit = 1001 if export else 20
        recent = await ch.query(
            _CHAINS + source + f" GROUP BY {_KEY} ORDER BY at_ms DESC,ref LIMIT {limit}", params
        )
        costs = await _costs(ch, [r["cost_ref"] for r in recent if r["cost_ref"]], params)
    except (ClickHouseError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "暂时无法读取请求记录") from exc
    if len(recent) > 1000:
        raise HTTPException(422, "导出超过 1,000 条请求，请缩小筛选范围")
    refs = [r["ref"] for r in recent]
    incidents = (
        {
            r.resource_id: r
            for r in await session.scalars(
                select(AuditLog)
                .where(AuditLog.resource_type == "traffic_incident", AuditLog.resource_id.in_(refs))
                .ext(distinct_on(AuditLog.resource_id))
                .order_by(AuditLog.resource_id, AuditLog.id.desc())
            )
        }
        if refs
        else {}
    )
    chains = []
    for row in recent:
        steps = [
            Attempt.model_validate(dict(zip(Attempt.model_fields, values, strict=True)))
            for values in row.pop("steps")
        ]
        linked = incidents.get(row["ref"])
        chains.append(
            Chain(
                request_id=row.pop("public_id"),
                model=row.pop("alias"),
                cost_micros=costs.get(row.pop("cost_ref")),
                incident=("open" if linked.action == "observability.open" else "resolved")
                if linked
                else None,
                revision=linked.id if linked else 0,
                stage=row.pop("final_stage"),
                error=row.pop("final_error"),
                steps=steps,
                **row,
            )
        )
    priced = [chain for chain in chains if chain.request_id]
    if priced and not export and allowed(request.app.state.enforcer, roles, "price_book", "read"):
        settings = request.app.state.settings
        try:
            async with (
                asyncio.timeout(0.2),
                valkey.connect(settings.gateway_valkey_url or settings.valkey_url) as cache,
            ):
                snapshots = await cache.mget(
                    [COST_PREFIX + str(chain.request_id) for chain in priced]
                )
                for item, raw in zip(priced, snapshots, strict=True):
                    if raw:
                        item.cost_decision = CostDecision.model_validate_json(raw)
        except (RedisError, TimeoutError, ValueError):
            # 快照只作为诊断补充，故障时仍可查看原追踪和结算成本。
            pass
    for quantile in ("p50", "p95", "p99"):
        v = counts[0][quantile]
        counts[0][quantile] = round(v) if v is not None else None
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
            "tenant_ref": filters.tenant_ref,
            "by_error": bool(filters.error_code),
            "by_version": bool(filters.upstream_version),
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
            "租户摘要",
            "请求成本微元（首行）",
            "工单状态",
            "工单事件",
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
        for index, step in enumerate(steps):
            row = [
                chain.ref,
                chain.at_ms,
                chain.scope,
                chain.model,
                chain.stage,
                chain.ok,
                chain.error,
                chain.tenant_ref,
                chain.cost_micros if index == 0 else None,
                chain.incident,
                chain.revision or None,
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


class IncidentIn(BaseModel):
    revision: int = Field(ge=0)
    note: str = Field(min_length=1, max_length=300, pattern=r"\S")
    at_ms: int = Field(ge=0, le=4294967295000)


@router.post("/traffic/{ref}/incident")
async def incident(
    ref: str,
    body: IncidentIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> int:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工")
    await require(request, session, principal, None, "observability", "read")
    await require(request, session, principal, None, "channel", "manage")
    if len(ref) != 32:
        raise HTTPException(422, "请求摘要无效")
    ch: ClickHouse | None = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(503, "追踪存储不可用")
    try:
        rows = await ch.query(
            "SELECT 1 FROM request_trace FINAL WHERE NOT succeeded AND "
            "occurred_at BETWEEN fromUnixTimestamp64Milli({ms:Int64})-INTERVAL 1 DAY "
            "AND fromUnixTimestamp64Milli({ms:Int64}) "
            "AND occurred_at<=now64(3) AND " + _REF + "={ref:String} LIMIT 1",
            {"ms": body.at_ms, "ref": ref},
        )
    except (ClickHouseError, httpx.HTTPError) as exc:
        raise HTTPException(503, "追踪存储不可用") from exc
    if not rows:
        raise HTTPException(404, "没有匹配的异常")
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": "trace:" + ref}
    )
    prev = await session.scalar(
        select(AuditLog)
        .where(AuditLog.resource_type == "traffic_incident", AuditLog.resource_id == ref)
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    if body.revision != (prev.id if prev else 0):
        raise HTTPException(409, "处置状态已更新，请刷新")
    state = "resolved" if prev and (prev.after or {}).get("state") == "open" else "open"
    saved = await audit.append(
        session,
        actor,
        "observability." + state,
        "traffic_incident",
        ref,
        before={"revision": body.revision},
        after={"state": state, "at_ms": body.at_ms},
        note=body.note.strip(),
    )
    revision = saved.id
    if state == "open":
        await session.execute(
            text("SELECT dispatch_duty('traffic', :event, 'P2', :summary)"),
            {
                "event": f"{ref}:{body.at_ms}:{revision}",
                "summary": f"单次调用异常 · 工单 #{revision}，请核查失败阶段。",
            },
        )
    await session.commit()
    return revision
