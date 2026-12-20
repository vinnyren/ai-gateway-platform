"""消费网关请求和部署尝试。重投沿用网关事件标识，查询 request_trace 时用 FINAL。"""

import hashlib
from datetime import UTC
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import PrincipalKind
from gw_contracts.request_trace import TRACE_STREAM, RequestTrace
from portal_worker.stream_sink import StreamSink


class TraceSink(StreamSink[RequestTrace]):
    delete_after_ack = True
    dead_letter_keeps_body = False

    def __init__(
        self,
        valkey: redis.Redis,
        ch: ClickHouse,
        *,
        engine: AsyncEngine | None = None,
        stream: str = TRACE_STREAM,
        **kwargs: Any,
    ) -> None:
        super().__init__(valkey, stream=stream, **kwargs)
        self.ch = ch
        self.engine = engine

    def parse(self, raw: str) -> RequestTrace:
        return RequestTrace.model_validate_json(raw)

    def describe_error(self, err: Exception) -> str:
        return type(err).__name__

    async def write(self, items: list[RequestTrace]) -> int:
        rows = []
        for event in items:
            row = event.model_dump()
            at = event.occurred_at.astimezone(UTC).replace(tzinfo=None)
            row["occurred_at"] = at.isoformat(timespec="milliseconds")
            rows.append(row)
        written = await self.ch.insert("request_trace", rows)
        if self.engine:
            await distribute(self.engine, items)
        return written


async def distribute(engine: AsyncEngine, items: list[RequestTrace]) -> None:
    """站内质量与故障队列。只分发绑定生效之后的脱敏指标，重放不生成新副本。"""
    rows = [
        {
            "org": e.principal_id,
            "token": e.token_id,
            "fingerprint": hashlib.sha256(e.request_id.encode()).hexdigest(),
            "at": e.occurred_at,
            "ok": e.succeeded,
            "stage": e.stage,
            "ms": e.duration_ms,
        }
        for e in items
        if e.kind == "request" and e.principal_kind == PrincipalKind.CUSTOMER_ORG
    ]
    if not rows:
        return
    async with engine.begin() as conn:
        await conn.execute(
            text("""
          INSERT INTO team_trace_feed(org_id,team_id,stream,fingerprint,at,ok,stage,duration_ms)
          SELECT t.customer_org_id,t.id,s.name,:fingerprint,:at,:ok,:stage,:ms
          FROM api_token k JOIN member m ON k.member_id=m.id AND k.customer_org_id=m.customer_org_id
          JOIN customer_team t ON t.id=m.customer_team_id AND t.customer_org_id=m.customer_org_id
          CROSS JOIN (VALUES ('quality'),('incident')) s(name)
          WHERE k.id::text=:token AND k.customer_org_id::text=:org
            AND :at>=greatest(t.routes_since,m.joined_team_at)
            AND :at>=now()-interval '30 days'
            AND ((s.name='quality' AND t.quality_feed)
              OR (s.name='incident' AND t.incident_feed AND NOT :ok))
          ON CONFLICT DO NOTHING"""),
            rows,
        )
        await conn.execute(text("DELETE FROM team_trace_feed WHERE at<now()-interval '30 days'"))
