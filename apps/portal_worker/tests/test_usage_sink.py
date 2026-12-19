import asyncio
import os
from datetime import UTC, datetime
from typing import Any

import pytest
import redis.asyncio as redis

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from gw_contracts.clickhouse_migrate import migrate, migrations
from gw_contracts.events import PrincipalKind, UsageEvent, UsageTokens
from portal_worker.settlement import Settled
from portal_worker.usage_sink import DEAD_LETTER_SUFFIX, UsageSink, cost_micros, to_row


def _event(call_id: str, **overrides: object) -> UsageEvent:
    fields: dict[str, object] = {
        "call_id": call_id,
        "principal_kind": PrincipalKind.DEPARTMENT,
        "principal_id": "dep-1",
        "token_id": "tok-1",
        "project_id": "prj-1",
        "employee_id": "emp-1",
        "model": "fake-chat",
        "channel_id": "chan-1",
        "usage": UsageTokens(
            input_tokens=30, cache_read_tokens=20, output_tokens=93, reasoning_tokens=7
        ),
        "response_cost": 0.00165,
        "succeeded": True,
        "occurred_at": datetime(2026, 12, 12, 19, 57, 6, 956838, tzinfo=UTC),
    }
    return UsageEvent.model_validate(fields | overrides)


async def _publish(valkey: "redis.Redis", stream: str, *events: UsageEvent) -> None:
    for event in events:
        await valkey.xadd(stream, {"event": event.model_dump_json()})


def _sink(
    valkey: "redis.Redis", ch: ClickHouse, stream: str, consumer: str = "c1", **kw: Any
) -> UsageSink:
    return UsageSink(valkey, ch, group="g", consumer=consumer, stream=stream, block_ms=50, **kw)


def test_usage_latency_distinguishes_unsampled_from_zero() -> None:
    legacy = to_row(_event("old"))
    assert legacy["duration_ms"] is None and legacy["first_byte_ms"] is None
    row = to_row(_event("new", duration_ms=123, first_byte_ms=0))
    assert (row["duration_ms"], row["first_byte_ms"]) == (123, 0)
    unknown = _event("unpriced", response_cost=None)
    assert not to_row(unknown)["cost_reported"]
    assert to_row(unknown, Settled(0, 0, 1))["cost_reported"]
    assert to_row(_event("free", response_cost=0))["cost_reported"]


def test_cost_micros_rounding() -> None:
    assert cost_micros(None) == 0
    assert cost_micros(0.00165) == 1650
    assert cost_micros(0.1 + 0.2) == 300_000  # 不受 float 二进制误差影响
    assert cost_micros(0.0000005) == 1  # 半微元向上
    assert cost_micros(0.0000004) == 0


async def test_migrations_are_idempotent(ch: ClickHouse) -> None:
    cluster = os.environ.get("WORKER_TEST_CLICKHOUSE_CLUSTER", "")
    assert await migrate(ch, cluster) == []  # 夹具已迁移过一次
    versions = [v for v, _ in migrations()]
    rows = await ch.query("SELECT version FROM schema_migrations ORDER BY version")
    assert [r["version"] for r in rows] == versions


async def test_events_land_in_clickhouse(
    valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    sink = _sink(valkey, ch, stream)
    await sink.ensure_group()
    await _publish(valkey, stream, _event("call-1"), _event("call-2", project_id=None))
    assert await sink.poll_once() == 2
    rows = await ch.query("SELECT * FROM usage_event FINAL ORDER BY call_id")
    assert [r["call_id"] for r in rows] == ["call-1", "call-2"]
    first = rows[0]
    assert first["principal_kind"] == "department" and first["principal_id"] == "dep-1"
    assert (first["input_tokens"], first["cache_read_tokens"], first["output_tokens"]) == (
        30,
        20,
        93,
    )
    assert first["reasoning_tokens"] == 7 and first["cost_micros"] == 1650
    assert first["occurred_at"] == "2026-12-12 19:57:06.956"
    assert first["bill_micros"] is None and first["usage_source"] == "upstream"
    assert rows[1]["project_id"] == ""
    # 已确认
    assert (await valkey.xpending(stream, "g"))["pending"] == 0


async def test_redelivery_is_deduplicated(
    valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    sink = _sink(valkey, ch, stream)
    await sink.ensure_group()
    await _publish(valkey, stream, _event("call-1"), _event("call-1"))
    await sink.poll_once()
    await _publish(valkey, stream, _event("call-1"))
    await sink.poll_once()
    rows = await ch.query("SELECT count() AS n, sum(cost_micros) AS cost FROM usage_event FINAL")
    assert rows == [{"n": 1, "cost": 1650}]


async def test_clickhouse_failure_keeps_messages_pending(
    valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    sink = _sink(valkey, ch, stream)
    await sink.ensure_group()
    await _publish(valkey, stream, _event("call-1"))
    real_insert = ch.insert

    async def broken(*args: object, **kwargs: object) -> int:
        raise ClickHouseError("down")

    ch.insert = broken  # type: ignore[method-assign]
    with pytest.raises(ClickHouseError):
        await sink.poll_once()
    assert (await valkey.xpending(stream, "g"))["pending"] == 1

    ch.insert = real_insert  # type: ignore[method-assign]
    # 重启后先处理本消费者未确认的消息
    assert await sink.drain_own_pending() == 1
    assert (await valkey.xpending(stream, "g"))["pending"] == 0
    assert (await ch.query("SELECT count() AS n FROM usage_event"))[0]["n"] == 1


async def test_stale_messages_of_dead_consumer_are_claimed(
    valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    dead = _sink(valkey, ch, stream, consumer="dead")
    await dead.ensure_group()
    await _publish(valkey, stream, _event("call-1"), _event("call-2"))
    # dead 读走消息后崩溃，未确认
    await valkey.xreadgroup("g", "dead", {stream: ">"}, count=10)
    alive = _sink(valkey, ch, stream, consumer="alive", claim_idle_ms=0)
    assert await alive.claim_stale() == 2
    assert (await valkey.xpending(stream, "g"))["pending"] == 0


async def test_poison_message_goes_to_dead_letter(
    valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    sink = _sink(valkey, ch, stream)
    await sink.ensure_group()
    await valkey.xadd(stream, {"event": "{not json"})
    await valkey.xadd(stream, {"other": "x"})
    await _publish(valkey, stream, _event("call-ok"))
    assert await sink.poll_once() == 1
    assert (await valkey.xpending(stream, "g"))["pending"] == 0
    dead: Any = await valkey.xrange(stream + DEAD_LETTER_SUFFIX)
    assert len(dead) == 2
    assert dead[0][1][b"event"] == b"{not json"


async def test_run_loop_stops(valkey: "redis.Redis", ch: ClickHouse, stream: str) -> None:
    sink = _sink(valkey, ch, stream)
    stop = asyncio.Event()
    task = asyncio.create_task(sink.run(stop))
    await _publish(valkey, stream, _event("call-1"))
    for _ in range(50):
        if (await ch.query("SELECT count() AS n FROM usage_event"))[0]["n"] == 1:
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 5)
    assert (await ch.query("SELECT count() AS n FROM usage_event"))[0]["n"] == 1


async def test_run_recovers_when_clickhouse_is_down_at_startup(
    valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    sink = _sink(valkey, ch, stream, retry_delay=0.05)
    await sink.ensure_group()
    await _publish(valkey, stream, _event("call-1"))
    real_insert = ch.insert
    ch.insert = _broken  # type: ignore[method-assign]
    with pytest.raises(ClickHouseError):
        await sink.poll_once()  # 留下一条本消费者未确认的消息，模拟崩溃前状态

    stop = asyncio.Event()
    task = asyncio.create_task(sink.run(stop))
    await asyncio.sleep(0.2)
    assert not task.done()  # ClickHouse 不可用时启动恢复失败，进程不退出
    await _publish(valkey, stream, _event("call-2"))
    ch.insert = real_insert  # type: ignore[method-assign]
    for _ in range(100):
        if (await valkey.xpending(stream, "g"))["pending"] == 0:
            rows = await ch.query("SELECT count() AS n FROM usage_event")
            if rows[0]["n"] == 2:
                break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 5)
    assert (await ch.query("SELECT count() AS n FROM usage_event"))[0]["n"] == 2
    assert (await valkey.xpending(stream, "g"))["pending"] == 0


async def _broken(*args: object, **kwargs: object) -> int:
    raise ClickHouseError("down")
