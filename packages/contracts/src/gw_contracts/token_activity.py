"""HTTP 请求租约与轮换截止时刻。以 Valkey 时钟串行化新请求和吊销，保留已接单的流。"""

from datetime import datetime
from uuid import UUID

from redis.asyncio import Redis


def keys(token: UUID) -> tuple[str, str]:
    prefix = f"gw:active:{{{token.hex}}}"
    return prefix, prefix + ":until"


_CLOCK = """
local t=redis.call('TIME')
local now=t[1]*1000+math.floor(t[2]/1000)
redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',now)
"""
_BEGIN = (
    _CLOCK
    + """
local cutoff=redis.call('GET',KEYS[2])
if cutoff and tonumber(cutoff)<=now then return 0 end
redis.call('ZADD',KEYS[1],now+3600000,ARGV[1])
redis.call('EXPIRE',KEYS[1],3601)
return 1
"""
)
_OBSERVE = (
    _CLOCK
    + """
if ARGV[1]~='' then
    local existing=redis.call('GET',KEYS[2])
    local cutoff=math.min(tonumber(existing) or tonumber(ARGV[1]),tonumber(ARGV[1]))
    redis.call('SET',KEYS[2],cutoff,'PX',math.max(0,cutoff-now)+86400000)
end
return redis.call('ZCARD',KEYS[1])
"""
)


async def begin(client: Redis, token: UUID, call: str) -> bool:
    return bool(await client.eval(_BEGIN, 2, *keys(token), call))


async def finish(client: Redis, token: UUID, call: str) -> None:
    await client.zrem(keys(token)[0], call)


async def observe(
    client: Redis, token: UUID, *, stop: bool = False, until: datetime | None = None
) -> int:
    # 避免较晚的宽限期覆盖即时撤销。只记录不含凭据的请求号。
    ms = "0" if stop else str(int(until.timestamp() * 1000)) if until else ""
    return int(await client.eval(_OBSERVE, 2, *keys(token), ms))
