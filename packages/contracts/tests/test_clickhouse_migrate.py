import asyncio
import os
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.clickhouse_migrate import (
    ClickHouseTopologyError,
    migrate,
    migrations,
    replicated_ddl,
)

CLICKHOUSE_URL = os.environ.get("WORKER_TEST_CLICKHOUSE_URL", "http://localhost:8123")
# 多副本集成测试：一个副本的 HTTP 地址、另一副本的 HTTP 地址与集群名，均给出才运行
CLUSTER_URLS = [u for u in os.environ.get("CLICKHOUSE_TEST_REPLICA_URLS", "").split(",") if u]
CLUSTER = os.environ.get("CLICKHOUSE_TEST_CLUSTER", "")


def test_replicated_ddl_rewrites_engines() -> None:
    assert replicated_ddl("ENGINE = ReplacingMergeTree(ingested_at)") == (
        "ENGINE = ReplicatedReplacingMergeTree(ingested_at)"
    )
    assert replicated_ddl("ENGINE=MergeTree ORDER BY v") == "ENGINE=ReplicatedMergeTree ORDER BY v"
    already = "ENGINE = ReplicatedMergeTree ORDER BY v"
    assert replicated_ddl(already) == already


def test_every_migration_uses_a_rewritable_engine() -> None:
    """迁移只写非复制的 *MergeTree 引擎，改写后每张表都是复制引擎。"""
    for version, sql in migrations():
        if "CREATE TABLE" not in sql:
            continue
        rewritten = replicated_ddl(sql)
        assert "ENGINE = Replicated" in rewritten, version


async def _client(url: str, database: str) -> ClickHouse:
    client = ClickHouse.create(url, database)
    try:
        await client.command("SELECT 1", use_db=False)
    except httpx.HTTPError as exc:
        await client.aclose()
        if os.environ.get("WORKER_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"ClickHouse 不可用：{exc}")
    return client


@pytest.fixture
async def single() -> AsyncIterator[ClickHouse]:
    client = await _client(CLICKHOUSE_URL, f"mig_t_{uuid.uuid4().hex[:8]}")
    yield client
    await client.command(f"DROP DATABASE IF EXISTS {client.database}", use_db=False)
    await client.aclose()


async def test_single_node_database_refuses_cluster_config(single: ClickHouse) -> None:
    """单机库不能被当成多副本继续迁移（否则新表会悄悄不复制）。"""
    await migrate(single)
    with pytest.raises(ClickHouseTopologyError):
        await migrate(single, "default")


async def test_rejects_bad_cluster_name(single: ClickHouse) -> None:
    with pytest.raises(ValueError):
        await migrate(single, "x' SETTINGS")


@pytest.mark.skipif(
    len(CLUSTER_URLS) < 2 or not CLUSTER,
    reason="需要 CLICKHOUSE_TEST_REPLICA_URLS（两个副本）与 CLICKHOUSE_TEST_CLUSTER",
)
async def test_replicated_migration_reaches_every_replica() -> None:
    database = f"mig_r_{uuid.uuid4().hex[:8]}"
    first = await _client(CLUSTER_URLS[0], database)
    second = await _client(CLUSTER_URLS[1], database)
    try:
        applied = await migrate(first, CLUSTER)
        assert applied == [version for version, _ in migrations()]
        assert await migrate(second, CLUSTER) == []  # 另一副本上已同步，不重复执行
        query = "SELECT name, engine FROM system.tables WHERE database = {db:String} ORDER BY name"
        tables = await second.query(query, {"db": database})
        assert tables and all(t["engine"].startswith("Replicated") for t in tables), tables
        # 单机配置连到 Replicated 库同样拒绝
        with pytest.raises(ClickHouseTopologyError):
            await migrate(second)
        await first.insert("usage_daily", [{"day": "2026-12-01", "principal_kind": "department"}])
        for _ in range(50):
            rows = await second.query("SELECT count() AS n FROM usage_daily")
            if rows[0]["n"] == 1:
                break
            await asyncio.sleep(0.1)
        assert rows[0]["n"] == 1
    finally:
        await first.command(
            f"DROP DATABASE IF EXISTS {database} ON CLUSTER '{CLUSTER}' SYNC", use_db=False
        )
        await first.aclose()
        await second.aclose()


@pytest.mark.skipif(
    len(CLUSTER_URLS) < 2 or not CLUSTER,
    reason="需要 CLICKHOUSE_TEST_REPLICA_URLS（两个副本）与 CLICKHOUSE_TEST_CLUSTER",
)
async def test_refuses_when_another_replica_has_single_node_database() -> None:
    """经还没有库的新副本迁移时，也要发现旧副本上的单机库（否则用量数据分裂到两种库）。"""
    database = f"mig_s_{uuid.uuid4().hex[:8]}"
    old = await _client(CLUSTER_URLS[0], database)
    new = await _client(CLUSTER_URLS[1], database)
    try:
        await migrate(old)
        with pytest.raises(ClickHouseTopologyError, match="Atomic"):
            await migrate(new, CLUSTER)
        rows = await new.query(
            "SELECT count() AS n FROM system.databases WHERE name = {db:String}",
            {"db": database},
            use_db=False,
        )
        assert rows[0]["n"] == 0  # 拒绝时不在新副本上建库
    finally:
        await old.command(f"DROP DATABASE IF EXISTS {database} SYNC", use_db=False)
        await new.command(f"DROP DATABASE IF EXISTS {database} SYNC", use_db=False)
        await old.aclose()
        await new.aclose()


@pytest.mark.skipif(
    len(CLUSTER_URLS) < 2 or not CLUSTER,
    reason="需要 CLICKHOUSE_TEST_REPLICA_URLS（两个副本）与 CLICKHOUSE_TEST_CLUSTER",
)
async def test_waits_until_configured_replicas_join() -> None:
    """配置的副本还没全部进入 remote_servers 时不建库（否则后到的副本上没有库）。"""
    database = f"mig_w_{uuid.uuid4().hex[:8]}"
    client = await _client(CLUSTER_URLS[0], database)
    try:
        with pytest.raises(ClickHouseTopologyError, match="配置为 3"):
            await migrate(client, CLUSTER, replicas=3)
        rows = await client.query(
            "SELECT count() AS n FROM system.databases WHERE name = {db:String}",
            {"db": database},
            use_db=False,
        )
        assert rows[0]["n"] == 0
        assert await migrate(client, CLUSTER, replicas=2)
    finally:
        await client.command(
            f"DROP DATABASE IF EXISTS {database} ON CLUSTER '{CLUSTER}' SYNC", use_db=False
        )
        await client.aclose()
