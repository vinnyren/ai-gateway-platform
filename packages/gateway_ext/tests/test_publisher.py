import os
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import redis.asyncio as redis

from gateway_ext import publisher
from gateway_ext.publisher import UsagePublisher
from gw_contracts.events import PrincipalKind, UsageEvent, UsageTokens

VALKEY_URL = os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15")


def _event() -> UsageEvent:
    return UsageEvent(
        call_id="call-1",
        principal_kind=PrincipalKind.DEPARTMENT,
        principal_id="dep-1",
        token_id="tok-1",
        model="m",
        channel_id="c",
        usage=UsageTokens(input_tokens=1),
        succeeded=True,
        occurred_at=datetime.now(UTC),
    )


async def _client() -> redis.Redis:
    client = redis.from_url(VALKEY_URL)
    try:
        await client.ping()
    except (OSError, redis.ConnectionError) as exc:
        await client.aclose()
        if os.environ.get("WORKER_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Valkey 不可用：{exc}")
    return client


async def test_publish_appends_to_stream() -> None:
    client = await _client()
    stream = f"test_pub_{uuid.uuid4().hex[:8]}"
    try:
        assert await UsagePublisher(client, stream).publish(_event())
        entries: Any = await client.xrange(stream)
        ((_, fields),) = entries
        assert UsageEvent.model_validate_json(fields[b"event"]).call_id == "call-1"
    finally:
        await client.delete(stream)
        await client.aclose()


async def test_publish_failure_does_not_raise() -> None:
    client = redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    assert await UsagePublisher(client).publish(_event()) is False
    await client.aclose()


async def test_publish_waits_for_replicas_and_reports_unreplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单实例没有从库：WAIT 恒为 0，重发几次后报告失败；每次都已写入（下游按 call_id 去重）。"""
    monkeypatch.setattr(publisher, "REPLICATION_RETRY_DELAYS_S", (0.0, 0.0))
    monkeypatch.setattr(publisher, "WAIT_TIMEOUT_MS", 10)
    client = await _client()
    stream = f"test_pub_{uuid.uuid4().hex[:8]}"
    try:
        assert await UsagePublisher(client, stream, min_replicas=1).publish(_event()) is False
        assert await client.xlen(stream) == 3
    finally:
        await client.delete(stream)
        await client.aclose()


async def test_publish_retries_when_master_refuses_without_replicas(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """主库 min-replicas-to-write 拒写（NOREPLICAS）时重发，而不是直接丢弃事件。"""
    monkeypatch.setattr(publisher, "REPLICATION_RETRY_DELAYS_S", (0.0,))
    monkeypatch.setattr(publisher, "WAIT_TIMEOUT_MS", 10)
    # 拒写策略作用于整台服务器。只使用独立启动的故障实例，测试永远不改 CONFIG。
    url = os.environ.get("VALKEY_FAULT_TEST_URL")
    if not url:
        pytest.skip("需要配置无副本且 min-replicas-to-write=1 的独立 Valkey")
    client = redis.from_url(url)
    stream = f"test_pub_{uuid.uuid4().hex[:8]}"
    try:
        config = await client.config_get("min-replicas-to-write")
        assert config["min-replicas-to-write"] == "1"
        with pytest.raises(redis.ResponseError, match="NOREPLICAS"):
            await client.set(stream, "isolated", ex=5)
        assert await UsagePublisher(client, stream, min_replicas=1).publish(_event()) is False
        assert await client.xlen(stream) == 0
        assert "0/1 replicas acknowledged" in caplog.text
    finally:
        await client.aclose()
