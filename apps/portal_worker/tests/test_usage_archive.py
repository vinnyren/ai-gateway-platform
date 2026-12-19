"""用量明细归档（方案 11.3）：13 个月前的明细重算日汇总后归档到对象存储，再删分区。"""

import gzip
import json
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.content_archive import ObjectStore
from gw_contracts.events import PrincipalKind, UsageEvent, UsageTokens
from portal_worker.rollup import WITH_ARCHIVING, rollup
from portal_worker.settlement import Settled
from portal_worker.usage_archive import ArchiveError, archive_usage, cutoff_month, rollup_range
from portal_worker.usage_sink import to_row

TZ = "Asia/Shanghai"
NOW = datetime(2027, 6, 15, 12, tzinfo=UTC)


def _event(call_id: str, at: datetime) -> UsageEvent:
    return UsageEvent.model_validate(
        {
            "call_id": call_id,
            "hold_id": f"h-{call_id}",
            "principal_kind": PrincipalKind.CUSTOMER_ORG,
            "principal_id": "org-1",
            "token_id": "tok-1",
            "model": "chat",
            "channel_id": "chan-1",
            "usage": UsageTokens(input_tokens=10, output_tokens=5),
            "response_cost": 0.001,
            "succeeded": True,
            "occurred_at": at,
        }
    )


async def _insert(ch: ClickHouse, *calls: tuple[str, datetime, int]) -> None:
    await ch.insert(
        "usage_event",
        [to_row(_event(c, at), Settled(bill, 1000, 1)) for c, at, bill in calls],
    )


async def _daily(ch: ClickHouse) -> dict[str, tuple[int, int]]:
    rows = await ch.query(
        "SELECT toString(day) AS day, sum(calls) AS calls, sum(bill_micros) AS bill"
        " FROM usage_daily FINAL GROUP BY day ORDER BY day"
    )
    return {r["day"]: (int(r["calls"]), int(r["bill"])) for r in rows}


def test_cutoff_and_rollup_range() -> None:
    assert cutoff_month(NOW) == 202605
    assert cutoff_month(datetime(2027, 1, 3, tzinfo=UTC)) == 202512
    # 北京时间的 12-01 从 UTC 11-30 16:00 开始，跨上一个分区：上月已归档就不再重算这一天
    assert rollup_range(202512, TZ, False) == (date(2025, 12, 1), date(2026, 1, 2))
    assert rollup_range(202512, TZ, True) == (date(2025, 12, 2), date(2026, 1, 2))
    assert rollup_range(202512, "UTC", True) == (date(2025, 12, 1), date(2026, 1, 1))


async def test_archive_moves_old_months_to_object_storage(
    ch: ClickHouse, objects: ObjectStore, portal_db: AsyncEngine
) -> None:
    await _insert(
        ch,
        ("a1", datetime(2025, 4, 10, 3, tzinfo=UTC), 100),
        # 北京时间 05-01 的两笔分属 04、05 两个 UTC 月份分区
        ("a2", datetime(2025, 4, 30, 20, tzinfo=UTC), 200),
        ("b1", datetime(2025, 5, 1, 2, tzinfo=UTC), 300),
        ("recent", datetime(2026, 6, 1, 2, tzinfo=UTC), 400),
    )
    report = await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW)
    assert (report.archived, report.rows, report.late) == ([202504, 202505], 3, [])

    left = await ch.query("SELECT call_id FROM usage_event ORDER BY call_id")
    assert [r["call_id"] for r in left] == ["recent"]
    # 日汇总保留了归档月份（含跨分区的那一天）的调用次数与消费金额
    daily = await _daily(ch)
    assert daily["2025-04-10"] == (1, 100)
    assert daily["2025-05-01"] == (2, 500)

    archives = await ch.query(
        "SELECT month, prefix, rows, days FROM usage_archive FINAL ORDER BY month"
    )
    assert [(a["month"], a["rows"], a["days"]) for a in archives] == [
        (202504, 2, 30),
        (202505, 1, 31),
    ]
    prefix = archives[0]["prefix"]
    manifest = json.loads(await objects.get(f"{prefix}manifest.json") or b"")
    assert manifest["rows"] == 2
    day = next(d for d in manifest["days"] if d["day"] == "2025-04-30")
    body = gzip.decompress(await objects.get(day["key"]) or b"")
    rows: list[dict[str, Any]] = [json.loads(line) for line in body.splitlines()]
    assert [(r["call_id"], r["bill_micros"]) for r in rows] == [("a2", 200)]

    # 即便同一秒又归档迟到行，也不能覆盖已校验的对象或日汇总。
    await _insert(ch, ("late", datetime(2025, 4, 10, 5, tzinfo=UTC), 900))
    again = await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW)
    assert (again.archived, again.rows, again.late) == ([202504], 1, [202504])
    assert gzip.decompress(await objects.get(day["key"]) or b"") == body
    assert (await _daily(ch))["2025-04-10"] == (1, 100)
    prefixes = await ch.query("SELECT prefix FROM usage_archive FINAL WHERE month = 202504")
    assert len({p["prefix"] for p in prefixes}) == 2


async def _calls(ch: ClickHouse, table: str) -> list[str]:
    rows = await ch.query(f"SELECT call_id FROM {table} ORDER BY call_id")
    return [r["call_id"] for r in rows]


async def test_archive_preserves_distinct_holds_and_indexes_only_settled_usage(
    ch: ClickHouse, objects: ObjectStore, portal_db: AsyncEngine
) -> None:
    shared = _event("same", datetime(2025, 4, 10, 3, tzinfo=UTC))
    settled = Settled(100, 1_000, 1)
    rows = [
        to_row(shared.model_copy(update={"principal_id": org, "hold_id": hold}), settled)
        for org, hold in [("a", "h1"), ("a", "h2"), ("b", "h3")]
    ]
    # 重投、旧数据、未结算数据；跨表重投在重算时也只算一次。
    await ch.insert("usage_event", [*rows, rows[0]])
    await ch.insert(
        "usage_event_archiving",
        [rows[1], to_row(shared.model_copy(update={"hold_id": None}), settled), to_row(shared)],
    )
    await rollup(ch, date(2025, 4, 10), date(2025, 4, 11), TZ, source=WITH_ARCHIVING)
    assert (await _daily(ch))["2025-04-10"] == (5, 400)
    report = await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW)
    assert report.rows == 5
    assert (await _daily(ch))["2025-04-10"] == (5, 400)
    index = await ch.query(
        "SELECT principal_id, hold_id FROM usage_archive_call FINAL ORDER BY hold_id"
    )
    assert [(r["principal_id"], r["hold_id"]) for r in index] == [
        ("a", "h1"),
        ("a", "h2"),
        ("b", "h3"),
    ]
    [archive] = await ch.query("SELECT prefix FROM usage_archive FINAL")
    body = await objects.get(f"{archive['prefix']}2025-04-10.jsonl.gz")
    assert body is not None
    holds = sorted(json.loads(line)["hold_id"] for line in gzip.decompress(body).splitlines())
    assert holds == ["", "h-same", "h1", "h2", "h3"]


async def test_write_during_archive_is_not_lost(
    ch: ClickHouse, objects: ObjectStore, portal_db: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """归档进行中写入的迟到明细不会被一起删掉：分区先整体移出，迟到行留在 usage_event。"""
    await _insert(ch, ("a1", datetime(2025, 4, 10, 3, tzinfo=UTC), 100))
    upload = ObjectStore.put_file
    writes: list[str] = []

    async def put_file_and_race(self: ObjectStore, key: str, path: str) -> None:
        if not writes:
            writes.append(key)
            await _insert(ch, ("racer", datetime(2025, 4, 10, 4, tzinfo=UTC), 1))
        await upload(self, key, path)

    monkeypatch.setattr(ObjectStore, "put_file", put_file_and_race)
    report = await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW)
    assert (report.archived, report.rows) == ([202504], 1)
    assert await _calls(ch, "usage_event") == ["racer"]
    assert await _calls(ch, "usage_event_archiving") == []
    assert await _calls(ch, "usage_archive_call") == ["a1"]  # 客户组织调用记入归档索引

    monkeypatch.setattr(ObjectStore, "put_file", upload)
    late = await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW.replace(hour=13))
    assert (late.rows, late.late) == (1, [202504])
    assert await _calls(ch, "usage_event") == []
    assert await _calls(ch, "usage_archive_call") == ["a1", "racer"]


async def test_failed_archive_resumes_from_staging(
    ch: ClickHouse, objects: ObjectStore, portal_db: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _insert(ch, ("a1", datetime(2025, 4, 10, 3, tzinfo=UTC), 100))
    upload = ObjectStore.put_file

    async def broken(self: ObjectStore, key: str, path: str) -> None:
        raise ArchiveError("object storage down")

    monkeypatch.setattr(ObjectStore, "put_file", broken)
    with pytest.raises(ArchiveError):
        await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW)
    assert await _calls(ch, "usage_event_archiving") == ["a1"]  # 没删，留在暂存表

    monkeypatch.setattr(ObjectStore, "put_file", upload)
    report = await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW.replace(hour=13))
    assert (report.archived, report.rows, report.late) == ([202504], 1, [])
    assert await _calls(ch, "usage_event_archiving") == []
    assert (await _daily(ch))["2025-04-10"] == (1, 100)


async def test_hold_created_during_archive_keeps_staging_and_blocks_move_on_retry(
    ch: ClickHouse, objects: ObjectStore, portal_db: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uuid

    from sqlalchemy import text

    from gw_contracts.retention_hold import holds

    at = datetime(2025, 4, 10, 3, tzinfo=UTC)
    principal = uuid.uuid4()
    row = to_row(_event("protected", at).model_copy(update={"principal_id": str(principal)}))
    await ch.insert("usage_event", [row])
    put = objects.put

    async def freeze_on_upload(key: str, body: bytes) -> None:
        await put(key, body)
        async with portal_db.begin() as conn:
            event_id = await conn.scalar(
                text("""
                INSERT INTO audit_log(occurred_at,actor,realm,action,resource_type,resource_id,
                    prev_hash,hash)
                VALUES (now(),'a','staff','governance.hold_create','hold','t','a','b')
                RETURNING id
            """)
            )
            await conn.execute(
                holds.insert().values(
                    id=event_id,
                    kind="customer_org",
                    principal_id=principal,
                    since=at.date(),
                    until=at.date(),
                )
            )

    monkeypatch.setattr(objects, "put", freeze_on_upload)
    result = await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW)
    assert result.held == [202504] and not result.archived
    assert await _calls(ch, "usage_event_archiving") == ["protected"]
    await ch.insert("usage_event", [row | {"call_id": "late"}])
    result = await archive_usage(ch, objects, db=portal_db, tz=TZ, now=NOW)
    assert result.held == [202504]
    assert await _calls(ch, "usage_event") == ["late"]
    assert not await ch.query("SELECT * FROM usage_archive")
