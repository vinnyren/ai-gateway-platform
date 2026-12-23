"""跨副本的渠道熔断。共享时钟、探测租约和代次防止过期回调提前恢复。"""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from gateway_ext.billing import _reject
from gateway_ext.publisher import _shared_client
from gw_contracts.governance import CIRCUIT_HOLDS

logger = logging.getLogger(__name__)

# 单渠道仅保留最近 N 个结果及最近一次各状态变更时间。读状态不抢探测名额。
_SCRIPT = """
local key = KEYS[1]
local now = tonumber(redis.call('TIME')[1])
local op, nonce = ARGV[1], ARGV[2]
local data = redis.call('HMGET',key,'until','lease','owner','epoch','samples',
                        'opened','probed','recovered','manual','retry')
local until_at = tonumber(data[1] or 0)
local lease = tonumber(data[2] or 0)
local owner = data[3] or ''
local epoch = data[4] or '0'
local samples = data[5] or ''
local _, bad = string.gsub(samples,'1','')
if op == 'read' then
    local status = 'closed'
    if data[9] then status = 'manual'
    elseif until_at > now then status = 'open'
    elseif until_at > 0 then status = lease > now and 'probing' or 'half_open' end
    return {status, #samples, bad, math.max(0, until_at-now, lease-now),
            tonumber(data[6] or 0),tonumber(data[7] or 0),tonumber(data[8] or 0)}
end
if op == 'start' then
    if data[9] or until_at > now then return {} end
    if until_at > 0 then
        if lease > now and owner ~= nonce then return {} end
        redis.call('HSET',key,'owner',nonce,'lease',now+tonumber(ARGV[3]),'probed',now)
        redis.call('EXPIRE',key,86400)
    end
    return {epoch}
end
if data[9] or epoch ~= ARGV[3] or (until_at > 0 and owner ~= nonce) then return 0 end
if op == 'skip' then
    if until_at > 0 then redis.call('HDEL',key,'owner','lease') end
    return 0
end
local window, percent, cooldown = tonumber(ARGV[4]),tonumber(ARGV[5]),tonumber(ARGV[6])
samples = string.sub(samples .. op,-window)
_, bad = string.gsub(samples,'1','')
if until_at > 0 or (#samples == window and bad*100 >= percent*window) then
    redis.call('HDEL',key,'owner','lease','retry')
    redis.call('HSET',key,'epoch',nonce)
    if op == '0' and until_at > 0 then
        redis.call('HSET',key,'until',0,'recovered',now)
        samples = ''
    else
        redis.call('HSET',key,'until',now+cooldown,'opened',now)
        -- 快速恢复不能抹去两次巡检之间发生的假恢复。
        local recovered = tonumber(data[8] or 0)
        if data[10] or (recovered > 0 and now >= recovered
            and now-recovered < 600 and until_at == 0) then
            -- 仅人工结单可发放一次半开探测机会。已锁定渠道不按冷却时间或 TTL 解锁。
            redis.call('HSET',key,'relapsed',now,'manual',now,'samples',samples)
            redis.call('PERSIST',key)
            redis.call('HSET',KEYS[2],ARGV[7],now)
            return 1
        end
    end
end
redis.call('HSET',key,'samples',samples)
redis.call('EXPIRE',key,86400)
return 1
"""


def _key(channel: str) -> str:
    return "gw:route:circuit:" + channel


async def status(channels: list[str]) -> dict[str, dict[str, Any]]:
    async with asyncio.timeout(0.3):
        async with _shared_client().pipeline(transaction=False) as pipe:
            for channel in channels:
                pipe.eval(_SCRIPT, 1, _key(channel), "read")
            rows = await pipe.execute()
    return {
        channel: {
            "state": state.decode() if isinstance(state, bytes) else state,
            "samples": n,
            "failures": bad,
            "seconds": seconds,
            "opened": opened or None,
            "probed": probed or None,
            "recovered": recovered or None,
        }
        for channel, (state, n, bad, seconds, opened, probed, recovered) in zip(
            channels, rows, strict=True
        )
    }


@dataclass
class Circuit:
    samples: int
    percent: int
    cooldown: int
    lease: int
    active: tuple[str, str, str] | None = None

    async def available(self, channels: list[str]) -> set[str]:
        try:
            rows = await status(channels)
        except Exception as exc:
            raise _reject(503, "circuit_unavailable", "无法核验渠道熔断状态") from exc
        return {name for name, row in rows.items() if row["state"] in ("closed", "half_open")}

    async def start(self, channel: str) -> None:
        nonce = uuid.uuid4().hex
        try:
            async with asyncio.timeout(0.3):
                result = await _shared_client().eval(
                    _SCRIPT, 1, _key(channel), "start", nonce, str(self.lease)
                )
        except Exception as exc:
            raise _reject(503, "circuit_unavailable", "无法核验渠道熔断状态") from exc
        if not result:
            raise _reject(503, "circuit_open", "此渠道暂时熔断，请稍后重试")
        self.active = (channel, nonce, result[0])

    async def finish(self, failed: bool | None) -> None:
        active, self.active = self.active, None
        if active is None:
            return
        channel, nonce, epoch = active
        try:
            async with asyncio.timeout(0.3):
                await _shared_client().eval(
                    _SCRIPT,
                    2,
                    _key(channel),
                    CIRCUIT_HOLDS,
                    "skip" if failed is None else str(int(failed)),
                    nonce,
                    epoch,
                    str(self.samples),
                    str(self.percent),
                    str(self.cooldown),
                    channel,
                )
        except Exception:
            logger.warning("channel circuit result unavailable")
