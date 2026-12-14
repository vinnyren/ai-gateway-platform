"""用量明细归档（方案 11.3）：明细 13 个月后降为日聚合，原始明细转冷存储。

``python -m portal_worker archive-usage``（每月执行）对 usage_event 中早于留存期的每个月份分区
（按 UTC 月份分区）依次：

1. 重算该月涉及各日的 usage_daily（含客户组织的消费金额 bill_micros），归档后库内只剩日聚合；
2. 按 UTC 自然日导出 ``usage_event FINAL`` 为 gzip 的 JSONEachRow，写入归档桶
   ``usage-event/<YYYYMM>/<归档时刻>/<YYYY-MM-DD>.jsonl.gz``，再写 ``manifest.json``；
3. 读回每个对象核对行数与摘要，并确认分区现有行数等于导出行数；
4. 在 usage_archive 记下归档，最后 ``DROP PARTITION``。

任一步失败都不删分区，下次运行整月重来（归档前缀带归档时刻，不覆盖此前的对象）。

报表按 WORKER_REPORT_TIMEZONE 切日，与 UTC 月份分区不对齐：月初那一日可能跨上一个分区。
上一个月份已归档时，那一日不再重算（它在上一个月归档时、本月分区还在的情况下已算全）；
月末那一日跨到的下一个分区一定还在（按月份从早到晚归档）。迟到事件让已归档的月份又出现分区时，
只归档这些迟到的行、不重算日汇总（否则会用残缺的明细覆盖完整的汇总），并告警。
"""

import gzip
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.content_archive import ObjectStore
from portal_worker.rollup import rollup

logger = logging.getLogger("portal_worker.usage_archive")

DETAIL_MONTHS = 13
PREFIX = "usage-event"


class ArchiveError(Exception):
    pass


def _month_start(month: int) -> datetime:
    return datetime(month // 100, month % 100, 1, tzinfo=UTC)


def _add_months(month: int, n: int) -> int:
    index = (month // 100) * 12 + month % 100 - 1 + n
    return (index // 12) * 100 + index % 12 + 1


def cutoff_month(now: datetime, months: int = DETAIL_MONTHS) -> int:
    """早于该月份（YYYYMM）的分区已过明细留存期。"""
    current = now.astimezone(UTC).year * 100 + now.astimezone(UTC).month
    return _add_months(current, -months)


def rollup_range(month: int, tz: str, previous_archived: bool) -> tuple[date, date]:
    """归档 month 前要重算的报表日 [since, until)。"""
    zone = ZoneInfo(tz)
    start, end = _month_start(month), _month_start(_add_months(month, 1))
    first = start.astimezone(zone).date()
    straddles = datetime.combine(first, time(), zone) < start
    since = first + timedelta(days=1) if straddles and previous_archived else first
    until = (end - timedelta(microseconds=1)).astimezone(zone).date() + timedelta(days=1)
    return since, until


@dataclass(slots=True)
class ArchiveReport:
    archived: list[int] = field(default_factory=list)
    rows: int = 0
    # 已归档过的月份又出现分区（迟到事件）：只归档迟到行，日汇总未重算
    late: list[int] = field(default_factory=list)


async def _partitions(ch: ClickHouse) -> list[int]:
    rows = await ch.query(
        "SELECT DISTINCT partition FROM system.parts WHERE database = currentDatabase()"
        " AND table = 'usage_event' AND active ORDER BY partition"
    )
    return [int(r["partition"]) for r in rows]


_RANGE = (
    " WHERE occurred_at >= {since:DateTime64(3, 'UTC')}"
    " AND occurred_at < {until:DateTime64(3, 'UTC')}"
)


async def _count(ch: ClickHouse, since: datetime, until: datetime) -> int:
    rows = await ch.query(
        "SELECT count() AS n FROM usage_event FINAL" + _RANGE,
        params={"since": _ts(since), "until": _ts(until)},
    )
    return int(rows[0]["n"])


def _ts(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M:%S.000")


async def _export_day(
    ch: ClickHouse, objects: ObjectStore, prefix: str, day: datetime
) -> dict[str, Any]:
    body = await ch.export(
        "SELECT * FROM usage_event FINAL" + _RANGE + " ORDER BY occurred_at, call_id",
        params={"since": _ts(day), "until": _ts(day + timedelta(days=1))},
    )
    raw = body.encode()
    rows = body.count("\n")
    key = f"{prefix}{day:%Y-%m-%d}.jsonl.gz"
    await objects.put(key, gzip.compress(raw, mtime=0))
    stored = await objects.get(key)
    if stored is None or gzip.decompress(stored) != raw:
        raise ArchiveError(f"归档对象 {key} 读回不一致")
    return {
        "day": f"{day:%Y-%m-%d}",
        "key": key,
        "rows": rows,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


async def archive_month(
    ch: ClickHouse,
    objects: ObjectStore,
    month: int,
    *,
    tz: str,
    previous_archived: bool,
    already_archived: bool,
    now: datetime,
) -> int:
    """归档一个月份分区并删除，返回归档行数。"""
    start, end = _month_start(month), _month_start(_add_months(month, 1))
    if not already_archived:
        since, until = rollup_range(month, tz, previous_archived)
        await rollup(ch, since, until, tz)
    prefix = f"{PREFIX}/{month}/{now:%Y%m%dT%H%M%SZ}/"
    days: list[dict[str, Any]] = []
    day = start
    while day < end:
        days.append(await _export_day(ch, objects, prefix, day))
        day += timedelta(days=1)
    exported = sum(int(d["rows"]) for d in days)
    present = await _count(ch, start, end)
    if present != exported:
        raise ArchiveError(
            f"{month} 导出 {exported} 行，分区现有 {present} 行（导出期间有写入），不删分区"
        )
    manifest = {
        "table": "usage_event",
        "month": month,
        "rows": exported,
        "days": days,
        "archived_at": now.isoformat(),
    }
    await objects.put(f"{prefix}manifest.json", json.dumps(manifest, ensure_ascii=False).encode())
    await ch.insert(
        "usage_archive",
        [
            {
                "month": month,
                "prefix": prefix,
                "rows": exported,
                "days": len(days),
                "archived_at": now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            }
        ],
    )
    # 分区 id 即 YYYYMM 整数，来自 system.parts，内联前已转为 int
    await ch.command(f"ALTER TABLE usage_event DROP PARTITION {int(month)}")
    return exported


async def archive_usage(
    ch: ClickHouse,
    objects: ObjectStore,
    *,
    tz: str,
    months: int = DETAIL_MONTHS,
    now: datetime | None = None,
) -> ArchiveReport:
    now = now or datetime.now(UTC)
    cutoff = cutoff_month(now, months)
    archived = {int(r["month"]) for r in await ch.query("SELECT DISTINCT month FROM usage_archive")}
    report = ArchiveReport()
    await objects.ensure_bucket()
    for month in await _partitions(ch):
        if month >= cutoff:
            continue
        again = month in archived
        rows = await archive_month(
            ch,
            objects,
            month,
            tz=tz,
            previous_archived=_add_months(month, -1) in archived,
            already_archived=again,
            now=now,
        )
        archived.add(month)
        report.archived.append(month)
        report.rows += rows
        if again:
            report.late.append(month)
        logger.info("archived usage_event %s: %d rows", month, rows)
    return report
