"""跨副本的全局并发租约。死亡进程的槽位自动过期，令牌标识不进入计数器。"""

import asyncio
import logging
import uuid
from contextvars import ContextVar
from typing import Any

from gateway_ext import admission
from gateway_ext.billing import _reject
from gateway_ext.publisher import _shared_client

KEY = "gw:routing:inflight"
# 由 Valkey 提供统一时钟；同一请求重试 EVAL 时沿用原槽位。
ACQUIRE = """
local now = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) and
    redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then
    return 0
end
redis.call('ZADD', KEYS[1], now + 3600, ARGV[1])
redis.call('EXPIRE', KEYS[1], 3601)
return 1
"""
_slot: ContextVar[str | None] = ContextVar("gw_in_flight", default=None)


async def acquire(proxy: Any) -> None:
    _slot.set(None)
    settings = getattr(proxy, "general_settings", None)
    cap = settings.get("global_max_parallel_requests") if settings else None
    if type(cap) is not int or cap < 1:
        return
    slot = uuid.uuid4().hex
    try:
        async with asyncio.timeout(1):
            accepted = await _shared_client().eval(ACQUIRE, 1, KEY, slot, str(cap))
    except Exception as exc:
        raise _reject(503, "capacity_unavailable", "全局并发计数不可用") from exc
    if not accepted:
        raise _reject(429, "rate_limit_exceeded", "网关并发已满，请稍后重试")
    _slot.set(slot)


async def release() -> None:
    await admission.release()
    slot = _slot.get()
    _slot.set(None)
    if slot is None:
        return
    try:
        async with asyncio.timeout(1):
            await _shared_client().zrem(KEY, slot)
    except Exception:
        logging.getLogger(__name__).warning("routing lease release unavailable")


async def in_flight() -> int | None:
    try:
        async with asyncio.timeout(1):
            client = _shared_client()
            now, _ = await client.time()
            return int(await client.zcount(KEY, f"({now}", "+inf"))
    except Exception:
        return None
