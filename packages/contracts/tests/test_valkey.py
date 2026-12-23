import asyncio
import os
import time
from typing import Any

import pytest
from redis.asyncio.sentinel import MasterNotFoundError, SentinelConnectionPool

from gw_contracts.valkey import (
    SentinelTarget,
    _FailoverConnection,
    _FailoverSSLConnection,
    connect,
    parse_sentinel_url,
)


def test_parse_full_url() -> None:
    target = parse_sentinel_url(
        "redis+sentinel://:p%40ss@s0.v:26379,s1.v:26379,10.0.0.3:26380/gateway/2"
        "?sentinel_password=sp&ssl=true"
    )
    assert target == SentinelTarget(
        nodes=[("s0.v", 26379), ("s1.v", 26379), ("10.0.0.3", 26380)],
        master="gateway",
        db=2,
        password="p@ss",
        sentinel_password="sp",
        ssl=True,
    )


def test_parse_defaults() -> None:
    target = parse_sentinel_url("redis+sentinel://s0:26379/mymaster")
    assert target.db == 0
    assert target.password is None
    assert target.sentinel_password is None
    assert target.ssl is False


@pytest.mark.parametrize(
    "url",
    [
        "redis://h:6379/0",
        "redis+sentinel://s0:26379",
        "redis+sentinel://s0:26379/m/0/extra",
        "redis+sentinel://s0/m",
        "redis+sentinel://s0:26379/m?unknown=1",
    ],
)
def test_parse_rejects(url: str) -> None:
    with pytest.raises(ValueError):
        parse_sentinel_url(url)


async def test_connect_plain_url_has_retry() -> None:
    client = connect("redis://localhost:6379/3")
    kwargs = client.connection_pool.connection_kwargs
    assert kwargs["db"] == 3
    assert kwargs["retry"].get_retries() > 0
    await client.aclose()


@pytest.mark.parametrize("ssl", [False, True])
async def test_connect_sentinel_url_uses_failover_connection(ssl: bool) -> None:
    query = "?ssl=true" if ssl else ""
    client = connect(f"redis+sentinel://:pw@s0:26379,s1:26379/gateway/1{query}")
    pool = client.connection_pool
    assert isinstance(pool, SentinelConnectionPool)
    assert pool.service_name == "gateway"
    assert pool.connection_class is (_FailoverSSLConnection if ssl else _FailoverConnection)
    assert pool.connection_kwargs["db"] == 1
    assert pool.connection_kwargs["password"] == "pw"
    await client.aclose()


SENTINEL_URL = os.environ.get("VALKEY_TEST_SENTINEL_URL")


@pytest.mark.skipif(not SENTINEL_URL, reason="需要 VALKEY_TEST_SENTINEL_URL 指向一套 Sentinel")
async def test_writes_survive_failover() -> None:
    """对真实 Sentinel 触发切换，持续写入不报错（集成测试，CI 中由 kind e2e 覆盖）。"""
    assert SENTINEL_URL
    client = connect(SENTINEL_URL)
    pool = client.connection_pool
    assert isinstance(pool, SentinelConnectionPool)
    master: Any = pool.get_master_address  # redis-py 未标注类型
    try:
        before = await master()
        sentinel = pool.sentinel_manager.sentinels[0]
        await sentinel.execute_command("SENTINEL", "FAILOVER", pool.service_name)
        # The raw discovery API can report an election in progress. Client writes must
        # still succeed. Pace polling so that it cannot starve the Sentinel event loop.
        deadline = time.monotonic() + 30
        async with asyncio.timeout_at(asyncio.get_running_loop().time() + 30):
            while True:
                assert await client.set("failover-probe", "electing")
                await asyncio.sleep(0.05)
                try:
                    current = await master()
                except MasterNotFoundError:
                    continue
                if current != before:
                    break
        assert time.monotonic() < deadline, "Sentinel 未在 30 s 内完成切换"
        for i in range(20):
            assert await client.set("failover-probe", str(i))
        assert await client.get("failover-probe") == b"19"
    finally:
        await client.aclose()
        for peer in pool.sentinel_manager.sentinels:
            await peer.aclose()
