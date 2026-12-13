"""审计日志复制到 ClickHouse（选型方案 P1 验收「审计入 ClickHouse」）。

门户 PostgreSQL 的 audit_log 是权威记录（append-only＋哈希链，方案 5.11）；这里按 id 增量
复制到 ClickHouse 的 audit_log，用于 3 年留存与大范围检索。

为什么按 id 水位复制不会漏行：门户追加审计时先取事务级 advisory lock，再读链尾、插入，
锁到提交才释放，所以审计行的提交顺序与 id 顺序一致，不会出现「小 id 晚提交」被水位跳过。
水位取 ClickHouse 里已有的最大 id；复制至少一次，表按 id 去重（ReplacingMergeTree）。
"""

import asyncio
import contextlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.clickhouse import ClickHouse

logger = logging.getLogger("portal_worker.audit_mirror")

_SELECT = text(
    """
    SELECT id, occurred_at, actor, realm, action, resource_type, resource_id,
           before, after, request_id, note, prev_hash, hash
    FROM audit_log WHERE id > :after ORDER BY id LIMIT :limit
    """
)


def _row(r: Any) -> dict[str, Any]:
    occurred: datetime = r["occurred_at"]
    return {
        "id": r["id"],
        "occurred_at": occurred.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f"),
        "actor": r["actor"],
        "realm": r["realm"],
        "action": r["action"],
        "resource_type": r["resource_type"],
        "resource_id": r["resource_id"],
        "before": None if r["before"] is None else json.dumps(r["before"], ensure_ascii=False),
        "after": None if r["after"] is None else json.dumps(r["after"], ensure_ascii=False),
        "request_id": r["request_id"],
        "note": r["note"],
        "prev_hash": r["prev_hash"],
        "hash": r["hash"],
    }


async def mirror_once(engine: AsyncEngine, ch: ClickHouse, batch: int = 5000) -> int:
    """把 ClickHouse 水位之后的审计行全部复制过去，返回复制行数。"""
    rows = await ch.query("SELECT max(id) AS watermark FROM audit_log")
    after = int(rows[0]["watermark"]) if rows else 0
    copied = 0
    while True:
        async with engine.connect() as conn:
            fetched = (
                (await conn.execute(_SELECT, {"after": after, "limit": batch})).mappings().all()
            )
        if not fetched:
            return copied
        await ch.insert("audit_log", [_row(r) for r in fetched])
        after = int(fetched[-1]["id"])
        copied += len(fetched)
        if len(fetched) < batch:
            return copied


async def run_periodic(
    engine: AsyncEngine, ch: ClickHouse, stop: asyncio.Event, *, interval: float
) -> None:
    """每 interval 秒复制一次，直到 stop。失败只记日志，下一轮从水位继续。"""
    while not stop.is_set():
        try:
            copied = await mirror_once(engine, ch)
            if copied:
                logger.info("audit mirror: %d rows copied to ClickHouse", copied)
        except Exception:
            logger.exception("audit mirror failed; will retry")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), interval)
