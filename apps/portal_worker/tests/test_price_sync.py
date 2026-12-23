"""价目表同步：门户库最新版本 → Valkey 售价快照；已是最新时不重复发布，被清空后自动补回。"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.price_snapshot import CURRENT_KEY, load_current, publish, version_key
from gw_domain.price_book import parse_rule
from portal_worker.price_sync import run_periodic, sync_once

# 只用到的列；权威 DDL 在 portal_api 迁移 0006
_DDL = "CREATE TABLE price_book (version INTEGER PRIMARY KEY, content JSONB NOT NULL)"


def _content(input_price: int) -> dict[str, Any]:
    rule = {"currency": "CNY", "input": input_price, "output": 4_000_000}
    return {
        "tiers": {"standard": 1_000_000, "vip": 500_000},
        "models": {"chat": {"base_cost": rule, "ratio_ppm": 2_000_000}},
        "exclusive": {"org-1": {"chat": rule}},
    }


@pytest.fixture
async def clean_valkey(valkey: "redis.Redis") -> AsyncIterator["redis.Redis"]:
    keys = [CURRENT_KEY, version_key(1), version_key(2)]
    await valkey.delete(*keys)
    yield valkey
    await valkey.delete(*keys)


async def _publish(pg: AsyncEngine, version: int, content: dict[str, Any]) -> None:
    async with pg.begin() as conn:
        await conn.execute(
            text("INSERT INTO price_book (version, content) VALUES (:v, CAST(:c AS JSONB))"),
            {"v": version, "c": json.dumps(content)},
        )


async def test_sync_follows_latest_version(pg: AsyncEngine, clean_valkey: "redis.Redis") -> None:
    async with pg.begin() as conn:
        await conn.execute(text(_DDL))
    assert await sync_once(pg, clean_valkey) is None  # 尚无价目表
    assert await load_current(clean_valkey) is None

    await _publish(pg, 1, _content(1_000_000))
    assert await sync_once(pg, clean_valkey) == 1
    assert await sync_once(pg, clean_valkey) is None  # 已是最新
    snapshot = await load_current(clean_valkey)
    assert snapshot is not None and snapshot.version == 1
    standard = parse_rule(snapshot.sell["tiers"]["standard"]["chat"]).rule
    vip = parse_rule(snapshot.sell["tiers"]["vip"]["chat"]).rule
    assert (standard.base.input, vip.base.input) == (2_000_000, 1_000_000)
    assert parse_rule(snapshot.sell["exclusive"]["org-1"]["chat"]).rule.base.input == 1_000_000

    await _publish(pg, 2, _content(3_000_000))
    assert await sync_once(pg, clean_valkey) == 2
    snapshot = await load_current(clean_valkey)
    assert snapshot is not None and snapshot.version == 2
    # 旧版本快照保留：结算进行中的调用仍可能引用它
    assert await clean_valkey.exists(version_key(1))

    # Valkey 丢失数据后下一轮自动补回
    await clean_valkey.delete(CURRENT_KEY, version_key(2))
    assert await sync_once(pg, clean_valkey) == 2
    assert (await load_current(clean_valkey)) == snapshot


async def test_publications_refresh_without_repricing(
    pg: AsyncEngine, clean_valkey: "redis.Redis"
) -> None:
    from gw_contracts.publication import CATALOG, PUBLICATION_KEY

    async with pg.begin() as conn:
        await conn.execute(text(_DDL))
        await conn.execute(
            text("CREATE TABLE catalog_release (model text, live jsonb, legacy boolean)")
        )
        await conn.execute(
            text("""
            CREATE TABLE channel (model text, status text, personal_connection_id uuid,
                compliance_level text, projected_at timestamptz, projection_error text,
                secret_expires_at timestamptz)
        """)
        )
        await conn.execute(
            text("""
            INSERT INTO channel VALUES ('chat','active',NULL,'official',now(),NULL,NULL)
        """)
        )
    await _publish(pg, 1, _content(123))
    try:
        assert await sync_once(pg, clean_valkey) == 1
        assert await clean_valkey.get(PUBLICATION_KEY) == b"{}"
        async with pg.begin() as conn:
            await conn.execute(
                text("""
                INSERT INTO catalog_release VALUES ('chat', CAST(:cfg AS jsonb),false)
            """),
                {"cfg": json.dumps({"audience": "customers", "rollout": 50})},
            )
        assert await sync_once(pg, clean_valkey) is None
        raw = await clean_valkey.get(PUBLICATION_KEY)
        assert raw is not None
        snapshot = CATALOG.validate_json(raw)
        assert snapshot["chat"].rollout == 50
        assert 0 < await clean_valkey.ttl(PUBLICATION_KEY) <= 60
        async with pg.begin() as conn:
            await conn.execute(text("UPDATE channel SET secret_expires_at=now()-interval '1 day'"))
        await sync_once(pg, clean_valkey)
        assert await clean_valkey.get(PUBLICATION_KEY) == b"{}"
        async with pg.begin() as conn:
            await conn.execute(text("UPDATE channel SET secret_expires_at=NULL"))
            await conn.execute(text("UPDATE catalog_release SET live=NULL"))
        await sync_once(pg, clean_valkey)
        assert await clean_valkey.get(PUBLICATION_KEY) == b"{}"
    finally:
        await clean_valkey.delete(PUBLICATION_KEY)


async def test_rollback_beats_catalog_interval_and_delayed_publisher(
    pg: AsyncEngine, clean_valkey: "redis.Redis"
) -> None:
    async with pg.begin() as conn:
        await conn.execute(text(_DDL))
    await _publish(pg, 1, _content(1_000_000))
    stop = asyncio.Event()
    task = asyncio.create_task(run_periodic(pg, clean_valkey, stop, interval=15))

    async def wait_version(version: int) -> None:
        async with asyncio.timeout(4):
            while await clean_valkey.get(CURRENT_KEY) not in (str(version), str(version).encode()):  # noqa: ASYNC110 - 观察跨进程 Valkey 指针
                await asyncio.sleep(0.05)

    try:
        await wait_version(1)
        await _publish(pg, 2, _content(3_000_000))
        await wait_version(2)
        previous = await load_current(clean_valkey)
        assert previous is not None and previous.version == 2
        await _publish(pg, 3, _content(1_000_000))
        await wait_version(3)
        await publish(clean_valkey, previous)
        active = await load_current(clean_valkey)
        assert active is not None and active.version == 3
        assert active.sell != previous.sell
    finally:
        stop.set()
        await task
