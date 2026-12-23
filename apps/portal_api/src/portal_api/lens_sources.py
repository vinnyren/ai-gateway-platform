"""可选的自托管观测源。仅向部署环境指定的服务读取计数器及 trace 质量分。"""

import asyncio
import json
import math
import os
import re
from datetime import datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel


class LensSource(BaseModel):
    source: str
    state: str
    detail: str


async def _read(
    origin: str, path: str, params: dict[str, str], auth: tuple[str, str] | None = None
) -> Any:
    url = httpx.URL(origin)
    if (
        not url.host
        or url.scheme not in ("http", "https")
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ValueError
    async with (
        asyncio.timeout(4),
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=3) as client,
        client.stream("GET", origin.rstrip("/") + path, params=params, auth=auth) as response,
    ):
        response.raise_for_status()
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            raw += chunk
            if len(raw) > 1024 * 1024:
                raise ValueError
    return json.loads(raw)


_ERRORS = (
    httpx.HTTPError,
    httpx.InvalidURL,
    TimeoutError,
    RecursionError,
    ValueError,
    TypeError,
    IndexError,
    KeyError,
    OverflowError,
)


async def metrics(hours: int) -> LensSource:
    source = LensSource(source="Prometheus", state="unconfigured", detail="未配置指标地址")
    origin = os.getenv("PORTAL_LENS_PROMETHEUS_URL")
    if not origin:
        return source
    try:
        result = await _read(
            origin, "/api/v1/query", {"query": f"sum(increase(gw_trace_dropped_total[{hours}h]))"}
        )
        if result["status"] != "success":
            raise ValueError
        vector = result["data"]["result"]
        if vector == []:
            source.state, source.detail = "empty", "无追踪丢失计数器样本"
        else:
            dropped = float(vector[0]["value"][1])
            if not math.isfinite(dropped) or dropped < 0:
                raise ValueError
            source.state = "partial" if dropped else "ok"
            source.detail = f"本期预计丢失 {math.ceil(dropped)} 条追踪事件"
    except _ERRORS:
        source.state, source.detail = "unavailable", "指标读取失败，无法确认追踪完整性"
    return source


async def trace_scores(end: datetime, hours: int) -> tuple[LensSource, dict[str, float]]:
    source = LensSource(source="Langfuse", state="unconfigured", detail="未配置质量评分读取")
    origin = os.getenv("PORTAL_LENS_LANGFUSE_URL")
    public = os.getenv("PORTAL_LENS_LANGFUSE_PUBLIC_KEY")
    secret = os.getenv("PORTAL_LENS_LANGFUSE_SECRET_KEY")
    if not (origin and public and secret):
        return source, {}
    try:
        result = await _read(
            origin,
            "/api/public/scores",
            {
                "name": "quality",
                "limit": "100",
                "fromTimestamp": (end - timedelta(hours=hours * 2)).isoformat(),
                "toTimestamp": end.isoformat(),
            },
            (public, secret),
        )
        data = result["data"]
        if not isinstance(data, list) or len(data) > 100:
            raise ValueError
        scores: dict[str, float] = {}
        for row in data:
            if not isinstance(row, dict):
                raise ValueError
            trace = row.get("traceId")
            score = row.get("value")
            if (
                row.get("name") == "quality"
                and isinstance(trace, str)
                and re.fullmatch("[0-9a-f]{32}", trace)
                and isinstance(score, int | float)
                and not isinstance(score, bool)
                and 0 <= score <= 1
            ):
                scores.setdefault(trace, float(score) * 100)
        source.state = "ok" if scores else "empty"
        if len(data) == 100 or len(data) != len(scores):
            source.state = "partial"
        source.detail = f"最近 {len(data)} 条评分，有效追踪 {len(scores)} 条"
        return source, scores
    except _ERRORS:
        source.state, source.detail = "unavailable", "质量评分读取失败"
        return source, {}
