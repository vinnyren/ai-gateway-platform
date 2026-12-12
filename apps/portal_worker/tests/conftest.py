"""worker 测试依赖真实的 Valkey 与 ClickHouse。

地址取自 WORKER_TEST_VALKEY_URL / WORKER_TEST_CLICKHOUSE_URL；连不上时跳过，
设置 WORKER_REQUIRE_SERVICES=1（CI）时改为失败。每个测试用独立的 stream 与数据库。
"""

import os
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
import redis.asyncio as redis

from portal_worker.clickhouse import ClickHouse
from portal_worker.migrate import migrate

VALKEY_URL = os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15")
CLICKHOUSE_URL = os.environ.get("WORKER_TEST_CLICKHOUSE_URL", "http://localhost:8123")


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
    await migrate(client)
    yield client
    await client.command(f"DROP DATABASE IF EXISTS {client.database}", use_db=False)
    await client.aclose()
