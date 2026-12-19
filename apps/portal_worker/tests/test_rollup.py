from datetime import UTC, date, datetime
from typing import Any

import redis.asyncio as redis

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import PrincipalKind, UsageEvent, UsageTokens
from portal_worker.rollup import UsageStream, recent_window, rollup
from portal_worker.usage_sink import to_row

TZ = "Asia/Shanghai"


def _event(call_id: str, at: datetime, **overrides: object) -> UsageEvent:
    fields: dict[str, object] = {
        "call_id": call_id,
        "principal_kind": PrincipalKind.DEPARTMENT,
        "principal_id": "dep-1",
        "token_id": "tok-1",
        "project_id": "prj-1",
        "employee_id": "emp-1",
        "model": "fake-chat",
        "channel_id": "chan-1",
        "usage": UsageTokens(input_tokens=10, output_tokens=5),
        "response_cost": 0.001,
        "succeeded": True,
        "occurred_at": at,
    }
    return UsageEvent.model_validate(fields | overrides)


async def _insert(ch: ClickHouse, *events: UsageEvent) -> None:
    await ch.insert("usage_event", [to_row(e) for e in events])


async def _daily(ch: ClickHouse) -> list[dict[str, Any]]:
    return await ch.query(
        "SELECT toString(day) AS day, project_id, model, calls, failed_calls,"
        " input_tokens, output_tokens, cost_micros FROM usage_daily FINAL"
        " ORDER BY day, project_id, model"
    )


async def test_rollup_counts_each_call_once(ch: ClickHouse) -> None:
    at = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
    # 同一 call_id 被重复投递两次：汇总只算一次
    await _insert(ch, _event("c1", at), _event("c1", at))
    await _insert(ch, _event("c2", at, succeeded=False), _event("c3", at, model="other"))
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 13), TZ)
    assert await _daily(ch) == [
        {
            "day": "2026-12-12",
            "project_id": "prj-1",
            "model": "fake-chat",
            "calls": 2,
            "failed_calls": 1,
            "input_tokens": 20,
            "output_tokens": 10,
            "cost_micros": 2000,
        },
        {
            "day": "2026-12-12",
            "project_id": "prj-1",
            "model": "other",
            "calls": 1,
            "failed_calls": 0,
            "input_tokens": 10,
            "output_tokens": 5,
            "cost_micros": 1000,
        },
    ]


async def test_rollup_cuts_days_in_report_timezone(ch: ClickHouse) -> None:
    # UTC 15:59 是上海 23:59（12-12），UTC 16:00 是上海 0:00（12-13）
    await _insert(
        ch,
        _event("late", datetime(2026, 12, 12, 15, 59, tzinfo=UTC)),
        _event("early", datetime(2026, 12, 12, 16, 0, tzinfo=UTC)),
    )
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 13), TZ)
    assert [(r["day"], r["calls"]) for r in await _daily(ch)] == [("2026-12-12", 1)]
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 14), TZ)
    assert [(r["day"], r["calls"]) for r in await _daily(ch)] == [
        ("2026-12-12", 1),
        ("2026-12-13", 1),
    ]


async def test_recompute_replaces_previous_rollup(ch: ClickHouse) -> None:
    at = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
    await _insert(ch, _event("c1", at))
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 13), TZ)
    await _insert(ch, _event("c2", at))  # 迟到事件
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 13), TZ)
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 13), TZ)
    rows = await _daily(ch)
    assert [(r["calls"], r["cost_micros"]) for r in rows] == [(2, 2000)]


def test_recent_window_includes_today_in_report_timezone() -> None:
    now = datetime(2026, 12, 12, 17, 0, tzinfo=UTC)  # 上海已是 12-13 凌晨
    assert recent_window(TZ, 3, now) == (date(2026, 12, 11), date(2026, 12, 14))


async def test_rebuild_in_new_timezone_drops_obsolete_groups(ch: ClickHouse) -> None:
    # UTC 17:00 在上海是次日 1:00
    await _insert(ch, _event("c1", datetime(2026, 12, 12, 17, 0, tzinfo=UTC)))
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 14), TZ)
    assert [(r["day"], r["calls"]) for r in await _daily(ch)] == [("2026-12-13", 1)]
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 14), "UTC")
    assert [(r["day"], r["calls"]) for r in await _daily(ch)] == [("2026-12-12", 1)]


async def test_rollup_distinguishes_free_from_missing_cost(ch: ClickHouse) -> None:
    at = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
    await _insert(
        ch,
        _event("free", at, response_cost=0.0),
        _event("missing", at, response_cost=None),
        _event("paid", at),
    )
    await rollup(ch, date(2026, 12, 12), date(2026, 12, 13), TZ)
    assert await ch.query(
        "SELECT calls, cost_micros, cost_missing_calls FROM usage_daily FINAL"
    ) == [{"calls": 3, "cost_micros": 1000, "cost_missing_calls": 1}]


async def test_empty_days_have_markers_only_after_successful_rollup(ch: ClickHouse) -> None:
    since, until = date(2026, 12, 12), date(2026, 12, 14)
    await rollup(ch, since, until, TZ)
    await rollup(ch, since, until, TZ)
    assert await ch.query("SELECT day, timezone FROM usage_rollup_day FINAL ORDER BY day") == [
        {"day": "2026-12-12", "timezone": TZ},
        {"day": "2026-12-13", "timezone": TZ},
    ]
    assert await _daily(ch) == []


async def test_stream_lag_and_pending_prevent_confirmation(
    ch: ClickHouse,
    valkey: "redis.Redis",
    stream: str,
) -> None:
    queue = UsageStream(valkey, "guard", stream)
    since, until = date(2026, 12, 12), date(2026, 12, 13)

    async def confirmed() -> bool:
        await rollup(ch, since, until, TZ, stream=queue)
        [row] = await ch.query("SELECT stream_synced FROM usage_rollup_day FINAL")
        return bool(row["stream_synced"])

    assert not await confirmed()
    await valkey.xgroup_create(stream, "guard", id="0", mkstream=True)
    assert await confirmed()
    key = await valkey.xadd(stream, {"event": "test"})
    assert not await confirmed()
    await valkey.xreadgroup("guard", "consumer", {stream: ">"}, count=1)
    assert not await confirmed()
    await valkey.xack(stream, "guard", key)
    assert await confirmed()
    await valkey.xadd(stream + ":dead", {"event": "malformed"})
    assert not await confirmed()
