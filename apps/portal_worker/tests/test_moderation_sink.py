"""内容安全命中落库（幂等、未知组织丢弃、坏消息进死信）与关键词表同步。"""

import uuid
from datetime import UTC, datetime
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from worker_billing import _org

from gw_contracts.moderation import TERMS_KEY, ModerationEvent, Stage, load_terms
from gw_domain.moderation import Term
from portal_worker.moderation_sink import ModerationSink, sync_terms
from portal_worker.stream_sink import DEAD_LETTER_SUFFIX


def _event(org: str, event_id: str | None = None) -> ModerationEvent:
    return ModerationEvent(
        event_id=event_id or uuid.uuid4().hex,
        call_id="call-1",
        customer_org_id=org,
        token_id="tok-1",
        model="m",
        stage=Stage.OUTPUT,
        labels=("prohibited",),
        provider="keyword",
        occurred_at=datetime.now(UTC),
    )


async def test_events_are_written_once(
    portal_db: AsyncEngine, valkey: "redis.Redis", stream: str
) -> None:
    org = await _org(portal_db, 0)
    sink = ModerationSink(valkey, portal_db, stream=stream, group="g", consumer="c")
    first = _event(org, "evt-1")
    assert await sink.write([first, _event(str(uuid.uuid4()))]) == 1  # 未知组织丢弃
    assert await sink.write([first]) == 0  # 重复投递
    async with portal_db.connect() as conn:
        rows = (await conn.execute(text("SELECT stage, labels FROM moderation_event"))).all()
    assert [(r.stage, r.labels) for r in rows] == [("output", ["prohibited"])]

    await sink.ensure_group()
    await valkey.xadd(stream, {"event": _event(org).model_dump_json()})
    await valkey.xadd(stream, {"event": _event("not-a-uuid").model_dump_json()})
    assert await sink.drain_own_pending() == 0
    response: Any = await valkey.xreadgroup("g", "c", {stream: ">"}, count=10)
    assert await sink._handle(response[0][1]) == 1
    assert await valkey.xlen(stream + DEAD_LETTER_SUFFIX) == 1
    await valkey.delete(stream, stream + DEAD_LETTER_SUFFIX)


async def test_terms_sync(portal_db: AsyncEngine, valkey: "redis.Redis") -> None:
    previous = await valkey.get(TERMS_KEY)
    try:
        await valkey.delete(TERMS_KEY)
        assert await sync_terms(portal_db, valkey) is True  # 空表也要写，网关据此知道已同步
        assert await load_terms(valkey) == []
        async with portal_db.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO moderation_term (id, term, label, created_by)"
                    " VALUES (:id, '违禁词', 'illegal', 'ops-1')"
                ),
                {"id": uuid.uuid4()},
            )
        assert await sync_terms(portal_db, valkey) is True
        assert await load_terms(valkey) == [Term("违禁词", "illegal")]
        assert await sync_terms(portal_db, valkey) is False
    finally:
        if previous is None:
            await valkey.delete(TERMS_KEY)
        else:
            await valkey.set(TERMS_KEY, previous)
