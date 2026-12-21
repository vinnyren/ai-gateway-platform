"""独立 OTLP 投影。自由文本、属性全集、原始消息、参数和身份均不进入存储。"""

import hashlib
import json
import re
import time
import zlib
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import httpx
from fastapi import HTTPException, Request
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from pydantic import BaseModel, Field

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api.api.traffic_routes import _COST_KEY, _REF, _costs

TraceId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
SpanId = Annotated[str, Field(pattern=r"^[a-f0-9]{16}$")]
_LIMIT = 2 * 1024 * 1024
_SECRET = re.compile(
    r"\bsk[-_]|gh[pousr]_|github_pat_|eyJ[\w-]{8}|AKIA[A-Z0-9]{16}|bearer\s|"
    r"private key|(?:api[_-]?key|password|secret|authorization|token)\s*[:=]",
    re.I,
)


def validate_text(value: str) -> str:
    if not value.strip() or "\x00" in value or _SECRET.search(value):
        raise ValueError("请移除凭证、敏感内容和空值")
    return value.strip()


def _label(value: Any) -> str:
    if (
        isinstance(value, str)
        and re.fullmatch(r"[\w.:/+-]{1,96}", value)
        and not _SECRET.search(value)
    ):
        return value
    return ""


def _count(value: Any) -> int | None:
    if isinstance(value, (str, int)) and re.fullmatch("[0-9]{1,12}", str(value)):
        return int(value)
    return None


def _project(span: dict[str, Any], now: int) -> dict[str, Any]:
    trace_id = span["traceId"].lower()
    span_id = span["spanId"].lower()
    parent = span.get("parentSpanId", "").lower()
    for name, size in ((trace_id, 32), (span_id, 16), (parent or span_id, 16)):
        if len(name) != size or not re.fullmatch("[a-f0-9]+", name) or not int(name, 16):
            raise ValueError
    start = int(span["startTimeUnixNano"]) // 1_000_000
    end = int(span["endTimeUnixNano"]) // 1_000_000
    if not now - 14 * 86400000 < start <= end <= now + 60_000 or parent == span_id:
        raise ValueError
    attrs = {}
    for item in span.get("attributes", []):
        val = item["value"]
        attrs[item["key"]] = val.get("stringValue", val.get("intValue"))
    tool = _label(attrs.get("gen_ai.tool.name"))
    model = _label(attrs.get("gen_ai.request.model") or attrs.get("gen_ai.response.model"))
    session = attrs.get("gen_ai.conversation.id") or attrs.get("session.id")
    operation = str(attrs.get("gen_ai.operation.name") or span.get("name", "")).split(" ")[0]
    kind = "step"
    if tool or operation in ("execute_tool", "tool"):
        kind = "tool"
    elif model or operation in ("chat", "text_completion", "generate_content"):
        kind = "chat"
    elif operation in ("invoke_agent", "agent", "create_agent"):
        kind = "agent"
    elif operation in ("retrieval", "retrieve"):
        kind = "retrieval"
    roles = []
    for event in span.get("events", []):
        role = event.get("name", "").removeprefix("gen_ai.").removesuffix(".message")
        if role in ("user", "assistant", "system", "choice", "tool"):
            roles.append("assistant" if role == "choice" else role)
    return {
        "_tenant": attrs.get("gateway.tenant_ref"),
        "_linked": attrs.get("gateway.trace_ref"),
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_id": parent,
        "session_ref": hashlib.sha256(str(session).encode()).hexdigest()[:16]
        if session
        else trace_id[:16],
        "operation": kind,
        "model": model,
        "tool": tool,
        "started_at": datetime.fromtimestamp(start / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[
            :-3
        ],
        "duration_ms": end - start,
        "failed": span.get("status", {}).get("code", 0) in (2, "2", "STATUS_CODE_ERROR"),
        "roles": roles[:32],
        "input_tokens": _count(attrs.get("gen_ai.usage.input_tokens")),
        "output_tokens": _count(attrs.get("gen_ai.usage.output_tokens")),
        "cost_micros": _count(attrs.get("gateway.cost_micros")),
    }


async def decode(request: Request, media: str) -> list[dict[str, Any]]:
    encoding = request.headers.get("content-encoding", "identity").lower()
    if encoding not in ("identity", "gzip") or media not in (
        "application/json",
        "application/x-protobuf",
    ):
        raise HTTPException(415, "请使用 OTLP/HTTP JSON 或 Protobuf")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > _LIMIT:
            raise HTTPException(413, "单批最多 2 MiB")
        raw.extend(chunk)
    try:
        if encoding == "gzip":
            inflater = zlib.decompressobj(31)
            raw = bytearray(inflater.decompress(raw, _LIMIT + 1))
            if len(raw) > _LIMIT:
                raise HTTPException(413, "解压后最多 2 MiB")
            if not inflater.eof or inflater.unused_data:
                raise ValueError
        now = time.time_ns() // 1_000_000
        rows = []
        if media == "application/json":
            for resource in json.loads(raw).get("resourceSpans", []):
                for scope in resource.get("scopeSpans", []):
                    for span in scope.get("spans", []):
                        rows.append(_project(span, now))
        else:
            body = ExportTraceServiceRequest.FromString(bytes(raw))
            for resource in body.resource_spans:
                for scope in resource.scope_spans:
                    for item in scope.spans:
                        rows.append(
                            _project(
                                MessageToDict(item)
                                | {
                                    "traceId": item.trace_id.hex(),
                                    "spanId": item.span_id.hex(),
                                    "parentSpanId": item.parent_span_id.hex(),
                                },
                                now,
                            )
                        )
        if len(rows) > 1000:
            raise HTTPException(413, "单批最多 1,000 个步骤")
        return rows
    except (
        DecodeError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
        zlib.error,
    ) as exc:
        raise HTTPException(400, "请检查步骤标识、父子关系和近 14 天的时间范围") from exc


class LensSpan(BaseModel):
    trace_id: TraceId
    span_id: SpanId
    parent_id: str
    session_ref: str
    operation: str
    model: str
    tool: str
    start_ms: int
    duration_ms: int | None
    failed: bool
    error: str
    roles: list[str]
    input_tokens: int | None
    output_tokens: int | None
    cost_micros: int | None
    source: str


class LensTrace(BaseModel):
    trace_id: TraceId
    source: str
    session_ref: str
    model: str
    at_ms: int
    duration_ms: int | None
    failures: int
    steps: int


# 与请求观测同一摘要。尝试按 attempt_id 区分，入口用请求摘要前半段。
_OTEL = """
SELECT trace_id,span_id,parent_id,session_ref,operation,model,tool,
    toUnixTimestamp64Milli(started_at) AS start_ms,duration_ms,failed,'' AS error,
    roles,input_tokens,output_tokens,cost_micros,'otel' AS source,'' AS cost_key
FROM lens_span FINAL WHERE started_at >= now64(3) - toIntervalHour({hours:UInt16})
"""
_GATEWAY = f"""
SELECT {_REF} AS trace_id,
    if(kind='request',substring(trace_id,1,16),
       substring(lower(hex(SHA256(attempt_id))),1,16)) AS span_id,
    if(kind='request','',substring(trace_id,1,16)) AS parent_id,
    substring(trace_id,1,16) AS session_ref,
    if(kind='request','request',stage) AS operation,
    model, '' AS tool, toUnixTimestamp64Milli(occurred_at)-toInt64(ifNull(duration_ms,0))
       AS start_ms, duration_ms, NOT succeeded AS failed,error_code AS error,
    CAST([], 'Array(String)') AS roles,NULL AS input_tokens,NULL AS output_tokens,
    NULL AS cost_micros,'gateway' AS source,if(kind='request',{_COST_KEY},'') AS cost_key
FROM request_trace FINAL WHERE occurred_at >= now64(3) - toIntervalHour({{hours:UInt16}})
"""
_STORAGE = (ClickHouseError, httpx.HTTPError, ValueError)


async def recent(
    ch: ClickHouse,
    *,
    hours: int = 336,
    model: str = "",
    errors: bool = False,
    query: str = "",
    session_only: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> list[LensTrace]:
    sql = f"""
        SELECT trace_id,source,
            argMin(events.session_ref,tuple(parent_id!='',start_ms,span_id)) AS session_ref,
            anyIf(model,model!='') AS alias,min(start_ms) AS at_ms,
            if(count(duration_ms)=0,NULL,max(start_ms+ifNull(duration_ms,0))-min(start_ms))
                AS elapsed,countIf(failed) AS failures,count() AS steps
        FROM ({_OTEL} UNION ALL {_GATEWAY}) AS events
        GROUP BY source,trace_id
        HAVING ({{model:String}}='' OR countIf(model={{model:String}})>0)
            AND (session_ref={{q:String}} OR ({{session_only:UInt8}}=0 AND
                 ({{q:String}}='' OR startsWith(trace_id,{{q:String}}))))
            AND failures >= {{errors:UInt8}}
        ORDER BY at_ms DESC,trace_id LIMIT {{limit:UInt16}} OFFSET {{offset:UInt32}}
    """
    try:
        rows = await ch.query(
            sql,
            {
                "hours": hours,
                "model": model,
                "errors": int(errors),
                "q": query,
                "session_only": int(session_only),
                "limit": limit,
                "offset": offset,
            },
        )
        return [LensTrace(**r, model=r["alias"], duration_ms=r["elapsed"]) for r in rows]
    except _STORAGE as exc:
        raise HTTPException(503, "无法读取追踪列表，请检查 ClickHouse 迁移") from exc


async def steps(ch: ClickHouse, ids: list[str], *, include_cost: bool = False) -> list[LensSpan]:
    if not ids:
        return []
    match = " AND trace_id IN {ids:Array(String)} "
    sql = f"""
        SELECT * FROM ({_OTEL}{match} UNION ALL {_GATEWAY}{match})
        ORDER BY trace_id,start_ms,parent_id!='',span_id LIMIT 10001
    """
    try:
        rows = await ch.query(sql, {"hours": 336, "ids": ids})
        if len(rows) > 10000:
            raise HTTPException(422, "超过 10,000 个步骤，请缩小范围")
        sources: dict[str, str] = {}
        for row in rows:
            if sources.setdefault(row["trace_id"], row["source"]) != row["source"]:
                raise HTTPException(409, "追踪编号与其他来源重复")
        if include_cost:
            today = datetime.now(UTC).date()
            refs = [r["cost_key"] for r in rows if r["cost_key"]]
            costs = await _costs(
                ch,
                refs,
                {
                    "start": (today - timedelta(days=14)).isoformat(),
                    "end": (today + timedelta(days=1)).isoformat(),
                    "tz": "UTC",
                },
            )
            for row in rows:
                if row["cost_key"]:
                    row["cost_micros"] = costs.get(row["cost_key"])
        return [LensSpan.model_validate(r) for r in rows]
    except _STORAGE as exc:
        raise HTTPException(503, "无法读取步骤，请检查追踪存储") from exc
