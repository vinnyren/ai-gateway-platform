"""内容安全：命中事件落库，关键词表同步到 Valkey（方案 5.12）。

- ModerationSink 消费 `moderation_events`，按 event_id 幂等写入 moderation_event；
  门户的 moderation-guard 据此按 24 小时命中次数自动冻结客户组织。
  客户组织 id 不存在（已删除或伪造）的事件丢弃并记日志，不卡住消费组。
- sync_terms 把门户库的关键词表发布为 Valkey `gw:moderation:terms`；内容不同才写。
"""

import asyncio
import contextlib
import logging
import uuid
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.content_policy import RESOURCE, ContentPolicy, PublishedContent, publish_content
from gw_contracts.lens_guard import GUARDS, LensGuard, publish_guard
from gw_contracts.moderation import (
    MODERATION_STREAM,
    TERMS_KEY,
    ModerationEvent,
    load_terms,
    publish_terms,
)
from gw_domain.moderation import Term
from portal_worker.stream_sink import StreamSink

logger = logging.getLogger("portal_worker.moderation_sink")

_INSERT = text(
    "INSERT INTO moderation_event"
    " (event_id, call_id, customer_org_id, token_id, model, stage, labels, provider, occurred_at)"
    " SELECT :event_id, :call_id, :org, :token_id, :model, :stage, :labels, :provider,"
    " :occurred_at WHERE EXISTS (SELECT 1 FROM customer_org WHERE id = :org)"
    " ON CONFLICT (event_id) DO NOTHING"
)
_TERMS = text("SELECT term, label FROM moderation_term ORDER BY term")


class ModerationSink(StreamSink[ModerationEvent]):
    def __init__(
        self,
        valkey: "redis.Redis",
        engine: AsyncEngine,
        *,
        stream: str = MODERATION_STREAM,
        **kwargs: Any,
    ) -> None:
        super().__init__(valkey, stream=stream, **kwargs)
        self.engine = engine

    def parse(self, raw: str) -> ModerationEvent:
        event = ModerationEvent.model_validate_json(raw)
        uuid.UUID(event.customer_org_id)  # 不是 uuid 的进死信
        return event

    async def write(self, items: list[ModerationEvent]) -> int:
        written = 0
        async with self.engine.begin() as conn:
            for event in items:
                result = await conn.execute(
                    _INSERT,
                    {
                        "event_id": event.event_id,
                        "call_id": event.call_id[:128],
                        "org": uuid.UUID(event.customer_org_id),
                        "token_id": event.token_id[:64],
                        "model": event.model[:200],
                        "stage": event.stage.value,
                        "labels": [label[:64] for label in event.labels],
                        "provider": event.provider[:32],
                        "occurred_at": event.occurred_at,
                    },
                )
                if result.rowcount:
                    written += 1
                else:
                    logger.info(
                        "moderation event %s skipped (duplicate or unknown org)", event.event_id
                    )
        return written


async def sync_terms(engine: AsyncEngine, valkey: "redis.Redis") -> bool:
    """返回本轮是否改写了 Valkey 中的关键词表。"""
    async with engine.connect() as conn:
        rows = (await conn.execute(_TERMS)).all()
    terms = [Term(str(row.term), str(row.label)) for row in rows]
    if await valkey.exists(TERMS_KEY) and await load_terms(valkey) == terms:
        return False
    await publish_terms(valkey, terms)
    logger.info("moderation terms published: %d", len(terms))
    return True


async def sync_guards(engine: AsyncEngine, valkey: "redis.Redis") -> int:
    """审批成功后门户立即下发。这里补偿 Valkey 重启、切换或短暂不可用。"""
    async with engine.connect() as conn:
        rows = (
            (
                await conn.execute(
                    text("""
            SELECT DISTINCT ON (g.model) g.model, g.version, g.rules
            FROM lens_guard g JOIN approval a ON a.id=g.approval_id
            WHERE a.type='lens_guard' AND a.target_id=g.model AND a.checker<>a.maker
                AND a.status IN ('approved','applied')
            ORDER BY g.model,g.version DESC
        """)
                )
            )
            .mappings()
            .all()
        )
    if not rows:
        return 0
    guards = [LensGuard.model_validate(dict(r)) for r in rows]
    remote = await valkey.hmget(GUARDS, [g.model for g in guards])
    restored = 0
    for guard, raw in zip(guards, remote, strict=True):
        if raw not in (guard.model_dump_json(), guard.model_dump_json().encode()):
            restored += int(await publish_guard(valkey, guard))
    return restored


async def sync_content_policy(engine: AsyncEngine, valkey: "redis.Redis") -> None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT id,after FROM audit_log WHERE resource_type=:res "
                    "AND resource_id='active' ORDER BY id DESC LIMIT 1"
                ),
                {"res": RESOURCE},
            )
        ).first()
    if row:
        await publish_content(
            valkey, PublishedContent(version=row.id, policy=ContentPolicy.model_validate(row.after))
        )


async def run_periodic(
    engine: AsyncEngine, valkey: "redis.Redis", stop: asyncio.Event, *, interval: float
) -> None:
    while not stop.is_set():
        try:
            await sync_terms(engine, valkey)
            await sync_content_policy(engine, valkey)
        except Exception:
            logger.exception("moderation term sync failed")
        try:
            await sync_guards(engine, valkey)
        except Exception:
            logger.exception("Lens guard sync failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
