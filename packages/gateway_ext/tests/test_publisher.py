import os
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import redis.asyncio as redis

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


async def test_publish_appends_to_stream() -> None:
    client = redis.from_url(VALKEY_URL)
    try:
        await client.ping()
    except (OSError, redis.ConnectionError) as exc:
        await client.aclose()
        if os.environ.get("WORKER_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Valkey 不可用：{exc}")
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
