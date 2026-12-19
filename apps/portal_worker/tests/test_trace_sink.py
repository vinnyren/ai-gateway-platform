"""成员相同、调用号相同的独立请求和重试，在 Valkey 重投后依然分别可见。"""

from datetime import UTC, datetime

import redis.asyncio as redis

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import PrincipalKind
from gw_contracts.request_trace import RequestTrace
from portal_worker.trace_sink import TraceSink


async def test_trace_redelivery_and_unmetered_attempt(
    valkey: redis.Redis, ch: ClickHouse, stream: str
) -> None:
    sink = TraceSink(valkey, ch, stream=stream, group="worker", consumer="test", block_ms=100)
    await sink.ensure_group()
    request = RequestTrace(
        kind="request",
        request_id="one",
        sequence=2,
        call_id="shared",
        principal_kind=PrincipalKind.DEPARTMENT,
        principal_id="department",
        token_id="token",
        model="chat",
        channel_id="second",
        stream=True,
        stage="complete",
        succeeded=True,
        occurred_at=datetime.now(UTC),
        duration_ms=1200,
        first_byte_ms=500,
    )
    failed = request.model_copy(
        update=dict(
            kind="attempt",
            attempt_id="a",
            sequence=1,
            channel_id="first",
            stage="upstream",
            succeeded=False,
            error_code="http_503",
            first_byte_ms=None,
        )
    )
    retried = request.model_copy(update=dict(kind="attempt", attempt_id="b", stage="retry"))
    other = request.model_copy(update={"request_id": "two", "sequence": 0, "channel_id": ""})
    for event in (request, failed, failed, retried, other, request):
        await valkey.xadd(stream, {"event": event.model_dump_json()})
    await valkey.xadd(stream, {"event": '{"request":"sensitive"}'})
    assert await sink.poll_once() == 6
    rows = await ch.query(
        "SELECT request_id, kind, attempt_id, sequence, stage, succeeded, error_code,"
        " first_byte_ms FROM request_trace FINAL ORDER BY request_id, kind, sequence"
    )
    assert [(r["request_id"], r["kind"], r["attempt_id"], r["sequence"]) for r in rows] == [
        ("one", "attempt", "a", 1),
        ("one", "attempt", "b", 2),
        ("one", "request", "", 2),
        ("two", "request", "", 0),
    ]
    assert rows[0]["error_code"] == "http_503" and not rows[0]["succeeded"]
    assert rows[0]["first_byte_ms"] is None and rows[2]["first_byte_ms"] == 500
    assert await ch.query("SELECT count() AS n FROM usage_event") == [{"n": 0}]
    assert await valkey.xlen(stream) == 0
    dead = await valkey.xrange(f"{stream}:dead")
    assert dead and len(dead) == 1 and "sensitive" not in str(dead)
    await valkey.delete(stream, f"{stream}:dead")
