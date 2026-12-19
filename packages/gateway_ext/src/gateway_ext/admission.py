"""多维准入。共享时钟一次核对所有作用域，任一不足则不消费其他维度的计数。"""

import asyncio
import logging
import uuid
from contextvars import ContextVar
from hashlib import sha256
from typing import Any

from prometheus_client import Gauge

from gateway_ext import source_ip
from gateway_ext.billing import _reject
from gateway_ext.http_contract import current
from gateway_ext.publisher import _shared_client
from gateway_ext.usage import token_principal
from gw_contracts.admission import AdmissionLimits
from gw_domain.network import client_ip

QUEUE = Gauge("gw_admission_waiting", "本副本因并发限制等待的请求数")
_SLOT: ContextVar[tuple[str, list[str]] | None] = ContextVar("scope_lease", default=None)
# 每个作用域各用一个每分钟清零的计数器和一份活动租约，Valkey 重连重发不重复扣量。
_CHECK = """
local now = tonumber(redis.call('TIME')[1])
local minute = math.floor(now / 60)
local slot, tokens = ARGV[1], tonumber(ARGV[2])
for i=1,#KEYS do
    local key = KEYS[i]
    local rpm, tpm, parallel = tonumber(ARGV[3*i]), tonumber(ARGV[3*i+1]), tonumber(ARGV[3*i+2])
    local count = key .. ':' .. minute
    local data = redis.call('HMGET', count, 'rpm', 'tpm', slot)
    if not data[3] then
        if rpm > 0 and tonumber(data[1] or '0') + 1 > rpm then return {1, i, 60-now%60} end
        if tpm > 0 and tonumber(data[2] or '0') + tokens > tpm then return {2, i, 60-now%60} end
    end
    if parallel > 0 then
        redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
        if not redis.call('ZSCORE',key,slot) and redis.call('ZCARD',key) >= parallel then
            return {3, i, 1}
        end
    end
end
for i=1,#KEYS do
    local key=KEYS[i]
    local count = key .. ':' .. minute
    if redis.call('HSETNX', count, slot, '1') == 1 then
        redis.call('HINCRBY', count, 'rpm', 1)
        redis.call('HINCRBY', count, 'tpm', tokens)
        redis.call('EXPIRE', count, 61)
    end
    if tonumber(ARGV[3*i+2]) > 0 then
        redis.call('ZADD',key,now+3600,slot)
        redis.call('EXPIRE',key,3601)
    end
end
return {0,0,0}
"""


def config(proxy: Any) -> AdmissionLimits:
    store = getattr(getattr(proxy, "proxy_config", None), "router_settings", None)
    router = getattr(proxy, "llm_router", None)
    if store is not None and store.source("routing_strategy_args") == "db":
        args = store.get("routing_strategy_args")
    elif router:
        args = router.settings().as_dict().get("routing_strategy_args")
    else:
        args = None
    try:
        return (
            AdmissionLimits.model_validate(args["gw_limits"])
            if isinstance(args, dict) and "gw_limits" in args
            else AdmissionLimits()
        )
    except ValueError as exc:
        raise _reject(503, "capacity_unavailable", "无法核验入口策略") from exc


async def acquire(limits: AdmissionLimits, auth: Any, data: dict[str, Any], tokens: int) -> None:
    _SLOT.set(None)
    if not limits.scopes:
        return
    meta = getattr(auth, "metadata", None)
    identity = token_principal(meta) if isinstance(meta, dict) else None
    ids = {
        "tenant": f"{identity[0].value}:{identity[1]}" if identity else "",
        "key": str(meta["token_id"]) if identity and isinstance(meta, dict) else "",
        "model": str(data.get("model") or ""),
    }
    keys = []
    names = []
    args: list[str] = []
    leased = []
    for rule in limits.scopes:
        if not any((rule.rpm, rule.tpm, rule.parallel)):
            continue
        if rule.scope == "ip":
            addr = client_ip(
                source_ip._peer(data), source_ip._forwarded_for(data), source_ip.trusted_hops()
            )
            ids["ip"] = str(addr) if addr else ""
        value = ids[rule.scope]
        if not value:
            raise _reject(403, "rate_identity_missing", "无法确定限流主体")
        name = "gw:{admission}:" + rule.scope + ":" + sha256(value.encode()).hexdigest()
        keys.append(name)
        if rule.parallel:
            leased.append(name)
        names.append(rule.scope)
        args.extend((str(rule.rpm), str(rule.tpm), str(rule.parallel)))
    if not keys:
        return
    slot = uuid.uuid4().hex
    end = asyncio.get_running_loop().time() + limits.wait_ms / 1000
    while True:
        try:
            async with asyncio.timeout(1):
                reason, pos, retry = await _shared_client().eval(
                    _CHECK, len(keys), *keys, slot, str(tokens), *args
                )
        except Exception as exc:
            raise _reject(503, "capacity_unavailable", "入口计数不可用") from exc
        if not reason:
            if leased:
                _SLOT.set((slot, leased))
            return
        remaining = end - asyncio.get_running_loop().time()
        if reason != 3 or remaining <= 0:
            if ctx := current.get():
                ctx.retry_after = retry
            scope = names[pos - 1]
            category = ("rpm", "tpm", "parallel")[reason - 1]
            raise _reject(429, f"rate_limit_{scope}_{category}", "请求超过入口限流策略")
        with QUEUE.track_inprogress():
            await asyncio.sleep(min(0.05, remaining))


async def release() -> None:
    lease = _SLOT.get()
    _SLOT.set(None)
    if lease:
        slot, keys = lease
        try:
            async with asyncio.timeout(1):
                await asyncio.gather(*(_shared_client().zrem(k, slot) for k in keys))
        except Exception:
            logging.getLogger(__name__).warning("admission slot release unavailable")
