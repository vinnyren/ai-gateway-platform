"""按模型、按来源对照相邻等长窗口。入口、计量和应用导入可能重叠，绝不混算。"""

import asyncio
import hashlib
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import lens_sources
from portal_api.api.traffic_routes import _REF
from portal_api.lens_eval import LensEval
from portal_api.lens_sources import LensSource
from portal_api.lens_traces import _label

Kind = Literal["cost", "quality", "latency", "failure"]


class LensMetric(BaseModel):
    kind: Kind
    source: str
    model: str
    value: float | None
    baseline: float | None
    samples: int
    previous: int
    missing: int
    previous_missing: int
    detail: str
    trace: str
    state: Literal["alert", "normal", "insufficient"]


class LensSession(BaseModel):
    session_ref: str
    trace: str
    model: str
    traces: int
    steps: int
    failed: int
    tools: int
    duration_ms: int
    cost_micros: int | None
    missing: int


class LensAnalysis(BaseModel):
    until: datetime
    hours: int
    sources: list[LensSource]
    metrics: list[LensMetric]
    sessions: list[LensSession]


def fingerprint(row: LensMetric, hours: int, version: int) -> str:
    # 同批证据只处置一次。无论读者、刷新时刻如何，证据与护栏版本不变则键不变。
    return hashlib.sha256(f"{hours}/{version}/{row.model_dump_json()}".encode()).hexdigest()


_WINDOW = """ WHERE stamp >= fromUnixTimestamp64Milli({start:Int64})
    AND stamp < fromUnixTimestamp64Milli({end:Int64}) """
_PERIOD = "stamp >= fromUnixTimestamp64Milli({mid:Int64})"
_STREAMS = {
    "usage": """
        SELECT occurred_at AS stamp,model,
            if(cost_reported,cost_micros,NULL) AS cost, duration_ms AS elapsed,
            NOT succeeded AS bad, '' AS code,'' AS ref FROM usage_event FINAL
    """
    + _WINDOW,
    "gateway": f"""
        SELECT occurred_at AS stamp,model,NULL AS cost,duration_ms AS elapsed,
            NOT succeeded AS bad,error_code AS code,{_REF} AS ref FROM request_trace FINAL
    """
    + _WINDOW
    + " AND kind='request' AND NOT startsWith(error_code,'lens_guard_')",
    "otel": """
        SELECT started_at AS stamp,model,cost_micros AS cost,duration_ms AS elapsed,
            failed AS bad,'' AS code,trace_id AS ref FROM lens_span FINAL
    """
    + _WINDOW
    + " AND operation='chat'",
}


_SESSIONS = """
    SELECT session_ref, argMax(trace_id,(failed,duration_ms,trace_id)) AS trace,
        argMaxIf(model,started_at,model!='') AS model_name,
        uniqExact(trace_id) AS traces, count() AS steps,countIf(failed) AS failed_count,
        countIf(operation='tool') AS tools,
        max(toUnixTimestamp64Milli(started_at)+toInt64(duration_ms))
            -min(toUnixTimestamp64Milli(started_at)) AS elapsed_ms,
        sumOrNullIf(cost_micros,operation='chat') AS amount,
        countIf(operation='chat' AND cost_micros IS NULL) AS missing
    FROM lens_span FINAL WHERE started_at>=fromUnixTimestamp64Milli({mid:Int64})
        AND started_at<fromUnixTimestamp64Milli({end:Int64})
    GROUP BY session_ref ORDER BY failed_count DESC, elapsed_ms DESC,session_ref LIMIT 51
"""
_SCORES = """
    SELECT trace_id,any(model) AS model_name, min(started_at) >= fromUnixTimestamp64Milli(
        {mid:Int64}) AS current
    FROM lens_span FINAL WHERE trace_id IN {ids:Array(String)} AND operation='chat'
        AND started_at>=fromUnixTimestamp64Milli({start:Int64})
        AND started_at<fromUnixTimestamp64Milli({end:Int64})
    GROUP BY trace_id HAVING uniqExact(model)=1 AND model_name!=''
"""


def _metric(
    kind: Kind, source: str, model: str, now: dict[str, Any], old: dict[str, Any], detail: str
) -> LensMetric:
    size = {"cost": "priced", "latency": "timed"}.get(kind, "total")
    n, p = now.get(size, 0), old.get(size, 0)
    value = float(now[kind]) if n else 0.0
    baseline = float(old[kind]) if p else 0.0
    enough = n >= 3 and (kind == "failure" or p >= 3)
    alert = False
    if kind == "failure":
        alert = now.get("failed", 0) >= 3 and value >= 20
    elif enough:
        if kind == "quality":
            alert = baseline - value >= 10
        elif kind == "cost":
            alert = value > 0 and value >= baseline * 1.5
        else:
            alert = value >= baseline * 1.5 and value - baseline >= 100
    return LensMetric(
        kind=kind,
        source=source,
        model=model,
        detail=detail,
        trace=now.get("trace", ""),
        value=round(value, 4) if n else None,
        baseline=round(baseline, 4) if p else None,
        samples=n,
        previous=p,
        missing=now.get("total", 0) - n,
        previous_missing=old.get("total", 0) - p,
        state="insufficient" if not enough else "alert" if alert else "normal",
    )


def _compare(rows: list[dict[str, Any]], source: str) -> list[LensMetric]:
    grouped: dict[str, dict[bool, dict[str, Any]]] = {}
    for row in rows:
        model = _label(row["model"])
        if model:
            grouped.setdefault(model, {})[bool(row["current"])] = row
    data = []
    for model, pair in grouped.items():
        now, old = pair.get(True, {}), pair.get(False, {})
        if source != "gateway":
            data.append(_metric("cost", source, model, now, old, "已上报的次均成本"))
        data.append(_metric("latency", source, model, now, old, "耗时 P95"))
        code = _label((now.get("errors") or [""])[0])
        detail = f"失败 {now.get('failed', 0)} 次" + ("，常见错误 " + code if code else "")
        data.append(_metric("failure", source, model, now, old, detail))
    return data


async def _evaluations(session: AsyncSession, start: datetime, end: datetime) -> list[LensMetric]:
    rows = (
        await session.execute(
            text("""
        SELECT DISTINCT ON (dataset,candidate_id,baseline_id,mode) * FROM lens_eval
        WHERE created_at>=:start AND created_at<:end
        ORDER BY dataset,candidate_id,baseline_id,mode,id DESC LIMIT 101
    """),
            {"start": start, "end": end},
        )
    ).mappings()
    data = []
    for row in rows:
        run = LensEval.model_validate(row)
        a, b = run.report.baseline, run.report.candidate
        n = len(run.report.case_ids)
        data.append(
            LensMetric(
                kind="quality",
                source="eval-" + run.mode,
                model=b.model,
                value=b.quality,
                baseline=a.quality,
                samples=n,
                previous=n,
                missing=0,
                previous_missing=0,
                trace="",
                detail=f"评测 #{run.id} · {run.dataset}，与 {a.model} 的同批样例比较",
                state="alert" if a.quality - b.quality >= 10 else "normal",
            )
        )
    return data


async def analyze(
    session: AsyncSession, ch: ClickHouse | None, hours: int, *, end: datetime | None = None
) -> LensAnalysis:
    end = end or datetime.now(UTC)
    mid = end - timedelta(hours=hours)
    start = mid - timedelta(hours=hours)
    params = {
        k: int(t.timestamp() * 1000) for k, t in (("start", start), ("mid", mid), ("end", end))
    }
    prometheus, (langfuse, scores) = await asyncio.gather(
        lens_sources.metrics(hours), lens_sources.trace_scores(end, hours)
    )
    runs = await _evaluations(session, mid, end)
    evals = LensSource(
        source="Lens 评测",
        state="partial" if len(runs) > 100 else "ok" if runs else "empty",
        detail=f"配对评测 {min(len(runs), 100)} 组，最多 100 组",
    )
    sources = [prometheus, langfuse, evals]
    data = LensAnalysis(until=end, hours=hours, sources=sources, metrics=runs[:100], sessions=[])
    labels = await session.execute(
        text("""
       SELECT c.model,l.created_at>=:mid present,count(*) total,
              avg((l.score+l.automated)/2.0) quality
       FROM lens_label l JOIN channel c ON c.id=l.channel_id
       WHERE l.created_at>=:start AND l.created_at<:end GROUP BY c.model,present
       ORDER BY c.model LIMIT 500
    """),
        {"start": start, "mid": mid, "end": end},
    )
    grouped: dict[str, dict[bool, dict[str, Any]]] = {}
    for entry in labels.mappings():
        grouped.setdefault(entry["model"], {})[entry["present"]] = dict(entry)
    for name, samples in grouped.items():
        data.metrics.append(
            _metric(
                "quality",
                "labels",
                name,
                samples.get(True, {}),
                samples.get(False, {}),
                "人工评分与候选命中率的均值",
            )
        )
    if ch is None:
        data.sources.append(
            LensSource(
                source="ClickHouse", state="unconfigured", detail="未配置分析库，无法核验调用及会话"
            )
        )
        return data
    for source, sql in _STREAMS.items():
        item = LensSource(source=source, state="unavailable", detail="ClickHouse 查询失败")
        try:
            rows = await ch.query(
                f"""
                SELECT model, {_PERIOD} AS current, count() AS total,
                    count(cost) AS priced,avgOrNull(cost) AS cost_avg,
                    count(elapsed) AS timed, quantileExactOrNull(0.95)(elapsed) AS latency,
                    countIf(bad) AS failed,100*countIf(bad)/count() AS failure,
                    topKIf(1)(code,bad AND code!='') AS errors,
                    argMax(ref,(bad,elapsed,ref)) AS trace
                FROM ({sql}) GROUP BY model,current ORDER BY model,current LIMIT 501
            """,
                params,
            )
            for row in rows:
                row["cost"] = row["cost_avg"]
            if len(rows) > 500:
                item.state, item.detail = "partial", "超过 500 组，请缩短时间范围"
            else:
                item.state = "ok" if rows else "empty"
                item.detail = "本期 " + str(sum(r["total"] for r in rows if r["current"])) + " 条"
                data.metrics.extend(_compare(rows, source))
        except (ClickHouseError, httpx.HTTPError):
            pass
        data.sources.append(item)
    try:
        sessions = await ch.query(_SESSIONS, params)
        data.sessions = [
            LensSession(
                **r,
                duration_ms=r["elapsed_ms"],
                failed=r["failed_count"],
                model=_label(r["model_name"]),
                cost_micros=r["amount"],
            )
            for r in sessions[:50]
        ]
        data.sources.append(
            LensSource(
                source="会话",
                state="partial" if len(sessions) > 50 else "ok" if sessions else "empty",
                detail=f"异常与长耗时优先，显示 {len(data.sessions)} 组",
            )
        )
    except (ClickHouseError, httpx.HTTPError):
        data.sources.append(LensSource(source="会话", state="unavailable", detail="会话读取失败"))
    if scores:
        try:
            matched = await ch.query(_SCORES, params | {"ids": list(scores)})
            by_model: dict[str, dict[bool, list[tuple[float, str]]]] = defaultdict(
                lambda: {False: [], True: []}
            )
            for r in matched:
                name = _label(r["model_name"])
                if name:
                    by_model[name][bool(r["current"])].append(
                        (scores[r["trace_id"]], r["trace_id"])
                    )
            for name, pair in by_model.items():
                sides = [
                    {
                        "total": len(xs),
                        "quality": sum(s for s, _ in xs) / len(xs),
                        "trace": min(xs)[1],
                    }
                    if xs
                    else {}
                    for xs in (pair[True], pair[False])
                ]
                data.metrics.append(
                    _metric("quality", "Langfuse", name, sides[0], sides[1], "单模型追踪平均质量分")
                )
            langfuse.detail += f"，匹配 {len(matched)} 条"
            if len(matched) != len(scores):
                langfuse.state = "partial"
        except (ClickHouseError, httpx.HTTPError):
            langfuse.state, langfuse.detail = "unavailable", "无法匹配质量评分与追踪"

    data.metrics.sort(key=lambda r: (r.state != "alert", r.model, r.kind, r.source))
    return data
