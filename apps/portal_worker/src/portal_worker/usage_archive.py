"""用量明细归档（方案 11.3）：明细 13 个月后降为日聚合，原始明细转冷存储。

``python -m portal_worker archive-usage``（每月执行）对 usage_event 中早于留存期的每个月份分区
（按 UTC 月份分区）依次：

1. ``MOVE PARTITION`` 把整个分区原子地移到暂存表 usage_event_archiving：之后迟到写入的明细落回
   usage_event，不会混进正在归档的数据，也不会在删除时被一起删掉；
2. 重算该月涉及各日的 usage_daily（含客户组织的消费金额 bill_micros），两表合起来算；
3. 按 UTC 自然日流式导出暂存分区为 gzip 的 JSONEachRow（边下载边压缩写临时文件，内存占用与
   数据量无关），上传到归档桶 ``usage-event/<YYYYMM>/<归档时刻>-<批次号>/<YYYY-MM-DD>.jsonl.gz``，
   再流式读回核对行数与 SHA-256；确认暂存分区行数等于导出行数后写 ``manifest.json``；
4. 把已结算的客户组织与预扣号记入 usage_archive_call（门户清理 PG 结算明细前据此确认已留存），
   在 usage_archive 记下归档，最后删除暂存分区。

任一步失败都不删数据：分区留在暂存表，下次运行先把暂存表里的月份做完（另起归档前缀，不覆盖
此前的对象）。

报表按 WORKER_REPORT_TIMEZONE 切日，与 UTC 月份分区不对齐：月初那一日可能跨上一个分区。
上一个月份已归档时，那一日不再重算（它在上一个月归档时、本月分区还在的情况下已算全）；
月末那一日跨到的下一个分区一定还在（按月份从早到晚归档）。迟到事件让已归档的月份又出现分区时，
只归档这些迟到的行、不重算日汇总（否则会用残缺的明细覆盖完整的汇总），并告警。
"""

import asyncio
import gzip
import hashlib
import json
import logging
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from gw_contracts import retention_hold
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.content_archive import ObjectStore
from gw_contracts.events import PrincipalKind
from portal_worker.rollup import WITH_ARCHIVING, rollup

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
    held: list[int] = field(default_factory=list)


LIVE = "usage_event"
STAGING = "usage_event_archiving"
_CHUNK = 1 << 20

_RANGE = (
    " WHERE occurred_at >= {since:DateTime64(3, 'UTC')}"
    " AND occurred_at < {until:DateTime64(3, 'UTC')}"
)


def _ts(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M:%S.000")


async def _partitions(ch: ClickHouse, table: str) -> set[int]:
    rows = await ch.query(
        "SELECT DISTINCT partition FROM system.parts WHERE database = currentDatabase()"
        " AND table = {table:String} AND active",
        {"table": table},
    )
    return {int(r["partition"]) for r in rows}


async def _staged_rows(ch: ClickHouse, start: datetime, end: datetime) -> int:
    rows = await ch.query(
        f"SELECT count() AS n FROM {STAGING} FINAL" + _RANGE,
        params={"since": _ts(start), "until": _ts(end)},
    )
    return int(rows[0]["n"])


def _digest_gz(path: str) -> tuple[str, int]:
    """gzip 文件解压后的 SHA-256 与行数（分块读，不整体解压到内存）。"""
    digest, rows = hashlib.sha256(), 0
    with gzip.open(path, "rb") as stored:
        while chunk := stored.read(_CHUNK):
            digest.update(chunk)
            rows += chunk.count(b"\n")
    return digest.hexdigest(), rows


async def _export_day(
    ch: ClickHouse, objects: ObjectStore, prefix: str, day: datetime, workdir: str
) -> dict[str, Any]:
    """流式导出暂存表一个 UTC 自然日的明细并上传，再流式读回核对。"""
    key = f"{prefix}{day:%Y-%m-%d}.jsonl.gz"
    path = os.path.join(workdir, "day.jsonl.gz")
    digest, rows = hashlib.sha256(), 0
    raw = await asyncio.to_thread(open, path, "wb")
    try:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as out:

            def sink(chunk: bytes) -> None:
                nonlocal rows
                digest.update(chunk)
                rows += chunk.count(b"\n")
                out.write(chunk)

            await ch.export(
                f"SELECT * FROM {STAGING} FINAL"
                + _RANGE
                + " ORDER BY occurred_at, principal_kind, principal_id, call_id, hold_id",
                sink,
                params={"since": _ts(day), "until": _ts(day + timedelta(days=1))},
            )
    finally:
        raw.close()
    await objects.put_file(key, path)
    back = os.path.join(workdir, "back.jsonl.gz")
    await objects.get_file(key, back)
    if await asyncio.to_thread(_digest_gz, back) != (digest.hexdigest(), rows):
        raise ArchiveError(f"归档对象 {key} 读回不一致")
    return {"day": f"{day:%Y-%m-%d}", "key": key, "rows": rows, "sha256": digest.hexdigest()}


async def _held(conn: AsyncConnection, ch: ClickHouse, month: int) -> bool:
    """整月分区不可部分删除。移动前和最终删除前各核查一次。"""
    await retention_hold.lock(conn)
    c = retention_hold.holds.c
    scopes = await conn.execute(
        select(retention_hold.holds).where(
            c.release_id.is_(None),
            c.since < _month_start(_add_months(month, 1)).date(),
            c.until >= _month_start(month).date(),
        )
    )
    for scope in scopes:
        rows = await ch.query(
            """SELECT 1 FROM (
                SELECT principal_kind,principal_id,occurred_at FROM usage_event
                UNION ALL
                SELECT principal_kind,principal_id,occurred_at FROM usage_event_archiving
            ) WHERE toYYYYMM(occurred_at)={month:UInt32}
              AND principal_kind={kind:String} AND principal_id={id:String}
              AND toDate32(occurred_at,'UTC') BETWEEN {since:Date32} AND {until:Date32}
              LIMIT 1""",
            {
                "month": str(month),
                "kind": scope.kind,
                "id": str(scope.principal_id),
                "since": scope.since.isoformat(),
                "until": scope.until.isoformat(),
            },
        )
        if rows:
            return True
    return False


async def archive_month(
    ch: ClickHouse,
    objects: ObjectStore,
    month: int,
    *,
    db: AsyncEngine,
    tz: str,
    previous_archived: bool,
    already_archived: bool,
    now: datetime,
) -> int | None:
    """归档一个月份并删除，返回归档行数。调用前该月的明细须已移入暂存表。"""
    start, end = _month_start(month), _month_start(_add_months(month, 1))
    if not already_archived:
        since, until = rollup_range(month, tz, previous_archived)
        await rollup(ch, since, until, tz, source=WITH_ARCHIVING)
    # 同秒的补归档也要保留上一批的对象，否则已写入的预扣号索引会失效。
    prefix = f"{PREFIX}/{month}/{now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex}/"
    days: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="archive-usage-") as workdir:
        day = start
        while day < end:
            days.append(await _export_day(ch, objects, prefix, day, workdir))
            day += timedelta(days=1)
    exported = sum(int(d["rows"]) for d in days)
    staged = await _staged_rows(ch, start, end)
    if staged != exported:
        raise ArchiveError(f"{month} 导出 {exported} 行，暂存分区有 {staged} 行，不删除")
    manifest = {
        "table": LIVE,
        "month": month,
        "rows": exported,
        "days": days,
        "archived_at": now.isoformat(),
    }
    blob = json.dumps(manifest, ensure_ascii=False).encode()
    await objects.put(f"{prefix}manifest.json", blob)
    if await objects.get(f"{prefix}manifest.json") != blob:
        raise ArchiveError(f"{month} 归档清单读回不一致，保留暂存分区")
    async with db.begin() as conn:
        if await _held(conn, ch, month):
            return None
        # 与导出使用相同的 FINAL。旧行和未结算事件仍导出，不能用来证明 PG 结算已留存。
        await ch.command(
            "INSERT INTO usage_archive_call (call_id, month, principal_id, hold_id)"
            f" SELECT DISTINCT call_id, {int(month)}, principal_id, hold_id FROM {STAGING} FINAL"
            f" WHERE toYYYYMM(occurred_at) = {int(month)} AND principal_kind = {{kind:String}}"
            " AND hold_id != '' AND bill_micros IS NOT NULL"
            " SETTINGS async_insert = 0",
            params={"kind": PrincipalKind.CUSTOMER_ORG.value},
        )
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
        await ch.command(f"ALTER TABLE {STAGING} DROP PARTITION {int(month)}")
    return exported


async def archive_usage(
    ch: ClickHouse,
    objects: ObjectStore,
    *,
    db: AsyncEngine,
    tz: str,
    months: int = DETAIL_MONTHS,
    now: datetime | None = None,
) -> ArchiveReport:
    if months < 1:
        raise ValueError("用量明细留存期限须为正")
    now = now or datetime.now(UTC)
    cutoff = cutoff_month(now, months)
    archived = {int(r["month"]) for r in await ch.query("SELECT DISTINCT month FROM usage_archive")}
    report = ArchiveReport()
    await objects.ensure_bucket()
    live = {m for m in await _partitions(ch, LIVE) if m < cutoff}
    # 暂存表里还有的月份：上次中途失败，接着做完
    for month in sorted(live | await _partitions(ch, STAGING)):
        async with db.begin() as conn:
            if await _held(conn, ch, month):
                report.held.append(month)
                break
            if month in live:
                await ch.command(
                    f"ALTER TABLE {LIVE} MOVE PARTITION {int(month)} TO TABLE {STAGING}"
                )
        again = month in archived
        rows = await archive_month(
            ch,
            objects,
            month,
            db=db,
            tz=tz,
            previous_archived=_add_months(month, -1) in archived,
            already_archived=again,
            now=now,
        )
        if rows is None:
            report.held.append(month)
            break
        archived.add(month)
        report.archived.append(month)
        report.rows += rows
        if again:
            report.late.append(month)
        logger.info("archived usage_event %s: %d rows", month, rows)
    return report
