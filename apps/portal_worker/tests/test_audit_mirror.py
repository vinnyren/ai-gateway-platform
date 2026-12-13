"""审计日志按 id 水位增量复制到 ClickHouse，重复执行不产生重复行。"""

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.clickhouse import ClickHouse
from portal_worker.audit_mirror import mirror_once

# 与门户迁移中的 audit_log 列一致（权威 DDL 在 portal_api 迁移 0001）
_DDL = """
CREATE TABLE audit_log (
    id BIGSERIAL PRIMARY KEY,
    occurred_at TIMESTAMPTZ NOT NULL,
    actor VARCHAR(255) NOT NULL,
    realm VARCHAR(50) NOT NULL,
    action VARCHAR(100) NOT NULL,
    resource_type VARCHAR(50) NOT NULL,
    resource_id VARCHAR(100) NOT NULL,
    before JSONB,
    after JSONB,
    request_id VARCHAR(100),
    prev_hash VARCHAR(64) NOT NULL,
    hash VARCHAR(64) NOT NULL UNIQUE,
    note TEXT
)
"""

T0 = datetime(2026, 12, 13, 1, 2, 3, 456789, tzinfo=UTC)


async def _insert(pg: AsyncEngine, n: int, start: int) -> None:
    async with pg.begin() as conn:
        for i in range(start, start + n):
            await conn.execute(
                text(
                    "INSERT INTO audit_log (occurred_at, actor, realm, action, resource_type,"
                    " resource_id, before, after, request_id, prev_hash, hash, note) VALUES"
                    " (:at, 'alice', 'staff', 'token.issue', 'api_token', :rid, NULL,"
                    " CAST(:after AS JSONB), NULL, :prev, :hash, :note)"
                ),
                {
                    "at": T0 + timedelta(seconds=i),
                    "rid": f"t{i}",
                    "after": json.dumps({"名称": f"令牌{i}", "n": i}),
                    "prev": f"{i - 1:064d}",
                    "hash": f"{i:064d}",
                    "note": "备注" if i % 2 else None,
                },
            )


async def test_mirror_is_incremental_and_idempotent(pg: AsyncEngine, ch: ClickHouse) -> None:
    async with pg.begin() as conn:
        await conn.execute(text(_DDL))
    assert await mirror_once(pg, ch) == 0

    await _insert(pg, 7, 1)
    assert await mirror_once(pg, ch, batch=3) == 7  # 分批
    assert await mirror_once(pg, ch) == 0  # 已到水位

    await _insert(pg, 2, 8)
    assert await mirror_once(pg, ch) == 2

    rows = await ch.query("SELECT * FROM audit_log FINAL ORDER BY id")
    assert [r["id"] for r in rows] == list(range(1, 10))
    first = rows[0]
    assert first["occurred_at"] == "2026-12-13 01:02:04.456789"
    assert json.loads(first["after"]) == {"名称": "令牌1", "n": 1}
    assert first["before"] is None and first["note"] == "备注"
    assert first["hash"] == f"{1:064d}" and first["prev_hash"] == f"{0:064d}"

    # 水位被人为回退（如重复投递）也不会产生重复行
    await ch.command("ALTER TABLE audit_log DELETE WHERE id > 5 SETTINGS mutations_sync = 1")
    assert await mirror_once(pg, ch) == 4
    count = await ch.query("SELECT count() AS c FROM audit_log FINAL")
    assert int(count[0]["c"]) == 9
