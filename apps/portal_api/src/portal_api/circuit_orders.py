"""将共享熔断器的人工隔离状态同步到工单。巡检仍可对同一证据补单。"""

import asyncio
import contextlib
import json
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts import valkey
from gw_contracts.governance import CIRCUIT_HOLDS
from portal_api import supply_guard

log = logging.getLogger(__name__)

# 只有已提交的结单才能解锁。若上次执行在提交后中断，下次仍能读到索引。
# 保留冷却和单探测租约。相邻两次工单即使快速处理也不得共用同一秒的证据。
_RELEASE = """
local channel, opened = ARGV[1], ARGV[2]
if redis.call('HGET',KEYS[1],channel) ~= opened then return 0 end
if redis.call('HGET',KEYS[2],'manual') == opened then
    local deadline = tonumber(redis.call('HGET',KEYS[2],'until') or 0)
    local now = tonumber(redis.call('TIME')[1])
    redis.call('HSET',KEYS[2],'until',math.max(deadline,now+1),'retry',1)
    redis.call('HDEL',KEYS[2],'manual','lease','owner')
    redis.call('EXPIRE',KEYS[2],86400)
end
return redis.call('HDEL',KEYS[1],channel)
"""


async def deliver(factory: async_sessionmaker[AsyncSession], url: str) -> None:
    async with valkey.connect(url, decode_responses=True) as cache:
        holds = await cache.hgetall(CIRCUIT_HOLDS)
        if not holds:
            return
        # 只查已被锁定的渠道。工单、值班通知及审计记录在一个数据库事务提交。
        async with factory.begin() as session:
            rows = await session.execute(
                text("""
                SELECT c.id, c.name, h.opened, o.id AS ticket, o.closed_at
                FROM jsonb_each_text(CAST(:holds AS jsonb)) h(name,opened)
                JOIN channel c ON c.name=h.name
                LEFT JOIN supply_order o ON o.channel_id=c.id
                  AND o.category=:category AND o.evidence='circuit:' || h.opened
                WHERE c.personal_connection_id IS NULL AND lower(c.status::text) <> 'archived'
                ORDER BY c.id
                """),
                {"holds": json.dumps(holds), "category": supply_guard.CIRCUIT_CATEGORY},
            )
            closed = []
            for row in rows:
                if row.closed_at:
                    closed.append((row.name, row.opened))
                elif row.ticket is None and row.opened.isdecimal() and len(row.opened) <= 12:
                    await supply_guard.circuit_order(session, row.id, int(row.opened))
        if closed:
            async with cache.pipeline(transaction=False) as pipe:
                for name, opened in closed:
                    pipe.eval(_RELEASE, 2, CIRCUIT_HOLDS, "gw:route:circuit:" + name, name, opened)
                await pipe.execute()


async def consume(factory: async_sessionmaker[AsyncSession], url: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            async with asyncio.timeout(5):
                await deliver(factory, url)
        except Exception:
            log.exception("共享熔断工单同步延迟，将自动重试")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), 1)
