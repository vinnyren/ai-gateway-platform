import asyncio
import base64
import os
from datetime import UTC, date, datetime
from typing import Any

import pytest
import redis.asyncio as redis
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.content_archive import (
    ContentKeyStore,
    KeyRing,
    ObjectStore,
    content_key,
    record_key,
    unseal,
)
from gw_contracts.events import ContentRecord, PrincipalKind
from portal_worker.content_sink import ContentSink
from portal_worker.stream_sink import DEAD_LETTER_SUFFIX

DAY = date(2026, 12, 12)


def _keyring() -> KeyRing:
    return KeyRing.parse("k1:" + base64.b64encode(os.urandom(32)).decode())


def _record(call_id: str, principal_id: str = "dep-1", **overrides: object) -> ContentRecord:
    fields: dict[str, object] = {
        "call_id": call_id,
        "principal_kind": PrincipalKind.DEPARTMENT,
        "principal_id": principal_id,
        "token_id": "tok-1",
        "model": "fake-chat",
        "succeeded": True,
        "occurred_at": datetime(2026, 12, 12, 10, 0, tzinfo=UTC),
        "request": [{"role": "user", "content": f"secret {call_id}"}],
        "response": {"choices": [{"message": {"content": "pong"}}]},
    }
    return ContentRecord.model_validate(fields | overrides)


async def _publish(valkey: "redis.Redis", stream: str, *records: ContentRecord) -> None:
    for record in records:
        await valkey.xadd(stream, {"event": record.model_dump_json()})


def _sink(
    valkey: "redis.Redis", keys: ContentKeyStore, objects: ObjectStore, stream: str
) -> ContentSink:
    return ContentSink(valkey, keys, objects, stream=stream, group="g", consumer="c1", block_ms=50)


async def _read(keys: ContentKeyStore, objects: ObjectStore, record: ContentRecord) -> Any:
    dek = await keys.data_key(record.principal_kind, record.principal_id, DAY, create=False)
    assert dek is not None
    blob = await objects.get(record_key(record))
    assert blob is not None
    return unseal(dek, record_key(record), blob)


async def test_content_is_encrypted_per_principal_day_and_removed_from_queue(
    valkey: "redis.Redis", pg: AsyncEngine, objects: ObjectStore, stream: str
) -> None:
    keys = ContentKeyStore(pg, _keyring())
    sink = _sink(valkey, keys, objects, stream)
    await sink.ensure_group()
    records = [_record("call-1"), _record("call-2"), _record("call-3", principal_id="dep-2")]
    await _publish(valkey, stream, *records)
    assert await sink.poll_once() == 3

    assert await valkey.xlen(stream) == 0  # 明文不在队列中留存
    for record in records:
        assert await _read(keys, objects, record) == record
    raw = await objects.get(record_key(records[0]))
    assert raw is not None and b"secret" not in raw
    async with pg.connect() as conn:
        rows = (await conn.execute(content_key.select())).all()
    assert sorted(r.principal_id for r in rows) == ["dep-1", "dep-2"]  # 每主体每日一把


async def test_redelivery_overwrites_same_object(
    valkey: "redis.Redis", pg: AsyncEngine, objects: ObjectStore, stream: str
) -> None:
    keys = ContentKeyStore(pg, _keyring())
    sink = _sink(valkey, keys, objects, stream)
    await sink.ensure_group()
    await _publish(valkey, stream, _record("call-1"), _record("call-1"))
    assert await sink.poll_once() == 2
    assert await objects.keys("department/dep-1/") == ["department/dep-1/2026-12-12/call-1"]


async def test_concurrent_key_creation_yields_one_key(pg: AsyncEngine) -> None:
    ring = _keyring()
    stores = [ContentKeyStore(pg, ring) for _ in range(5)]
    deks = await asyncio.gather(
        *(s.data_key(PrincipalKind.DEPARTMENT, "dep-1", DAY, create=True) for s in stores)
    )
    assert len(set(deks)) == 1


async def test_destroyed_day_drops_late_content(
    valkey: "redis.Redis", pg: AsyncEngine, objects: ObjectStore, stream: str
) -> None:
    keys = ContentKeyStore(pg, _keyring())
    await keys.data_key(PrincipalKind.DEPARTMENT, "dep-1", DAY, create=True)
    async with pg.begin() as conn:
        await conn.execute(
            update(content_key).values(wrapped_dek=None, destroyed_at=datetime.now(UTC))
        )
    sink = _sink(valkey, keys, objects, stream)
    await sink.ensure_group()
    await _publish(valkey, stream, _record("call-late"))
    assert await sink.poll_once() == 0
    assert await objects.keys("") == []
    assert (await valkey.xpending(stream, "g"))["pending"] == 0


async def test_storage_failure_keeps_content_pending(
    valkey: "redis.Redis", pg: AsyncEngine, objects: ObjectStore, stream: str
) -> None:
    keys = ContentKeyStore(pg, _keyring())
    sink = _sink(valkey, keys, objects, stream)
    await sink.ensure_group()
    await _publish(valkey, stream, _record("call-1"))
    real_put = objects.put

    async def broken(*args: object, **kwargs: object) -> None:
        raise OSError("s3 down")

    objects.put = broken  # type: ignore[method-assign]
    with pytest.raises(ExceptionGroup):
        await sink.poll_once()
    assert (await valkey.xpending(stream, "g"))["pending"] == 1

    objects.put = real_put  # type: ignore[method-assign]
    assert await sink.drain_own_pending() == 1
    assert await valkey.xlen(stream) == 0


async def test_poison_message_dead_letter_has_no_body(
    valkey: "redis.Redis", pg: AsyncEngine, objects: ObjectStore, stream: str
) -> None:
    sink = _sink(valkey, ContentKeyStore(pg, _keyring()), objects, stream)
    await sink.ensure_group()
    await valkey.xadd(stream, {"event": '{"call_id": "x", "request": "secret"}'})
    assert await sink.poll_once() == 0
    dead: Any = await valkey.xrange(stream + DEAD_LETTER_SUFFIX)
    assert len(dead) == 1 and b"event" not in dead[0][1]
    assert b"secret" not in str(dead).encode()
    await valkey.delete(stream + DEAD_LETTER_SUFFIX)
