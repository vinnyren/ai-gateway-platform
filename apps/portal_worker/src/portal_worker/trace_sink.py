"""消费网关请求和部署尝试。重投沿用网关事件标识，查询 request_trace 时用 FINAL。"""

from datetime import UTC
from typing import Any

import redis.asyncio as redis

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.request_trace import TRACE_STREAM, RequestTrace
from portal_worker.stream_sink import StreamSink


class TraceSink(StreamSink[RequestTrace]):
    delete_after_ack = True
    dead_letter_keeps_body = False

    def __init__(
        self, valkey: redis.Redis, ch: ClickHouse, *, stream: str = TRACE_STREAM, **kwargs: Any
    ) -> None:
        super().__init__(valkey, stream=stream, **kwargs)
        self.ch = ch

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
        return await self.ch.insert("request_trace", rows)
