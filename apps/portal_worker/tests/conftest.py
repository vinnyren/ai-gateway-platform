"""worker 测试依赖真实的 Valkey、ClickHouse、PostgreSQL 与 S3 兼容对象存储。

地址取自 WORKER_TEST_VALKEY_URL / WORKER_TEST_CLICKHOUSE_URL / WORKER_TEST_POSTGRES_URL
（缺省用 PORTAL_TEST_ADMIN_URL）/ TEST_S3_URL；连不上时跳过，
设置 WORKER_REQUIRE_SERVICES=1（CI）时改为失败。每个测试用独立的 stream、数据库与 bucket。
另设 WORKER_TEST_CLICKHOUSE_CLUSTER（集群名）时，ClickHouse 库按多副本（Replicated 库）建，
用于在多副本 ClickHouse 上跑同一套测试。
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import httpx
import pytest
import redis.asyncio as redis
from alembic import command
from alembic.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.clickhouse_migrate import migrate
from gw_contracts.content_archive import ObjectStore, metadata

VALKEY_URL = os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15")
CLICKHOUSE_URL = os.environ.get("WORKER_TEST_CLICKHOUSE_URL", "http://localhost:8123")
CLICKHOUSE_CLUSTER = os.environ.get("WORKER_TEST_CLICKHOUSE_CLUSTER", "")
POSTGRES_URL = os.environ.get(
    "WORKER_TEST_POSTGRES_URL",
    os.environ.get("PORTAL_TEST_ADMIN_URL", "postgresql://postgres@localhost:5432/postgres"),
)
S3_URL = os.environ.get("TEST_S3_URL", "http://localhost:8333")
S3_ACCESS_KEY = os.environ.get("TEST_S3_ACCESS_KEY", "gw-access")
S3_SECRET_KEY = os.environ.get("TEST_S3_SECRET_KEY", "gw-secret")


def _unavailable(what: str, exc: Exception) -> None:
    if os.environ.get("WORKER_REQUIRE_SERVICES") == "1":
        raise exc
    pytest.skip(f"{what} 不可用：{exc}")


@pytest.fixture
async def valkey() -> AsyncIterator["redis.Redis"]:
    client = redis.from_url(VALKEY_URL)
    try:
        await client.ping()
    except (OSError, redis.ConnectionError) as exc:
        await client.aclose()
        _unavailable("Valkey", exc)
    yield client
    await client.aclose()


@pytest.fixture
def stream() -> str:
    return f"test_usage_{uuid.uuid4().hex[:8]}"


@pytest.fixture
async def ch() -> AsyncIterator[ClickHouse]:
    client = ClickHouse.create(CLICKHOUSE_URL, f"test_{uuid.uuid4().hex[:8]}")
    try:
        await client.command("SELECT 1", use_db=False)
    except httpx.HTTPError as exc:
        await client.aclose()
        _unavailable("ClickHouse", exc)
    await migrate(client, CLICKHOUSE_CLUSTER)
    yield client
    on_cluster = f" ON CLUSTER '{CLICKHOUSE_CLUSTER}' SYNC" if CLICKHOUSE_CLUSTER else ""
    await client.command(f"DROP DATABASE IF EXISTS {client.database}{on_cluster}", use_db=False)
    await client.aclose()


async def _pg_admin(sql: str) -> None:
    conn = await asyncpg.connect(POSTGRES_URL)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


@pytest.fixture
async def pg() -> AsyncIterator[AsyncEngine]:
    """独立数据库，只建 content_key 表（生产中由 portal_api 迁移创建，见其一致性测试）。"""
    name = f"worker_t_{uuid.uuid4().hex[:8]}"
    try:
        await _pg_admin(f'CREATE DATABASE "{name}"')
    except (OSError, asyncpg.PostgresError) as exc:
        _unavailable("PostgreSQL", exc)
    base = POSTGRES_URL.rsplit("/", 1)[0].replace("postgresql://", "postgresql+asyncpg://", 1)
    engine = create_async_engine(f"{base}/{name}")
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
    yield engine
    await engine.dispose()
    await _pg_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


PORTAL_DIR = Path(__file__).resolve().parents[2] / "portal_api"


@pytest.fixture(scope="session")
def migrated_portal() -> Iterator[str]:
    """和门户测试使用同一隔离方式。每个测试克隆一次已完整迁移的空库。"""
    name = f"worker_tpl_{uuid.uuid4().hex[:8]}"
    try:
        asyncio.run(_pg_admin(f'CREATE DATABASE "{name}"'))
    except (OSError, asyncpg.PostgresError) as exc:
        _unavailable("PostgreSQL", exc)
    try:
        base = POSTGRES_URL.rsplit("/", 1)[0].replace("postgresql://", "postgresql+asyncpg://", 1)
        cfg = Config(str(PORTAL_DIR / "alembic.ini"))
        cfg.attributes["database_url"] = f"{base}/{name}"
        command.upgrade(cfg, "head")
        yield name
    finally:
        asyncio.run(_pg_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
async def portal_db(migrated_portal: str) -> AsyncIterator[AsyncEngine]:
    name = f"worker_p_{uuid.uuid4().hex[:8]}"
    await _pg_admin(f'CREATE DATABASE "{name}" TEMPLATE "{migrated_portal}"')
    base = POSTGRES_URL.rsplit("/", 1)[0].replace("postgresql://", "postgresql+asyncpg://", 1)
    engine = create_async_engine(f"{base}/{name}")
    try:
        yield engine
    finally:
        await engine.dispose()
        await _pg_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
async def objects() -> AsyncIterator[ObjectStore]:
    """共用一个测试桶，每个测试一个独立根前缀。

    SeaweedFS 每个桶独占一组卷，逐测试建桶会很快耗尽卷配额。
    """
    store = ObjectStore.create(
        S3_URL, "gw-test", S3_ACCESS_KEY, S3_SECRET_KEY, root=f"worker-{uuid.uuid4().hex[:8]}"
    )
    try:
        await store.ensure_bucket()
    except (BotoCoreError, ClientError) as exc:
        _unavailable("S3", exc)
    yield store
    await store.delete_prefix("")
