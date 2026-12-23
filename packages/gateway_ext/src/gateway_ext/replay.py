"""仅保存请求摘要和状态；同一已认证的令牌下重复请求不进入模型与预扣阶段。"""

import asyncio
import logging
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from gateway_ext.billing import _reject
from gateway_ext.publisher import _shared_client
from gateway_ext.usage import token_principal
from gw_contracts.customer_management import attribution

logger = logging.getLogger(__name__)
_CLAIM = """
local prior = redis.call('HMGET',KEYS[1],'id','signature','status')
if prior[1] then return prior end
redis.call('HSET',KEYS[1],'id',ARGV[1],'signature',ARGV[2],'status','pending')
redis.call('EXPIRE',KEYS[1],ARGV[3])
return {}
"""
_FINISH = """
if redis.call('HGET',KEYS[1],'id') == ARGV[1] then
    redis.call('HSET',KEYS[1],'status',ARGV[2])
    redis.call('EXPIRE',KEYS[1],ARGV[3])
end
"""


@dataclass
class Replay:
    key: str
    claimed: str = ""
    original: str = ""
    status: str = ""
    ttl: int = 0

    async def claim(self, auth: Any, request_id: str, digest: str, ttl: int) -> None:
        key = getattr(auth, "metadata", None)
        owner = token_principal(key) if isinstance(key, dict) else None
        if not owner or not isinstance(key, dict):
            raise _reject(400, "idempotency_unsupported", "幂等键仅适用于门户令牌")
        if not re.fullmatch(r"[A-Za-z0-9._:/+-]{1,128}", self.key):
            raise _reject(400, "invalid_idempotency_key", "幂等键须为 1 至 128 位安全字符")
        mapped = attribution.get()
        scope = [
            owner[0].value,
            owner[1],
            str(key["token_id"]),
            str(mapped.member) if mapped else "",
            self.key,
        ]
        cache_key = "gw:replay:" + sha256("\0".join(scope).encode()).hexdigest()
        self.ttl = ttl
        try:
            # 处理中至少覆盖门户最大请求时限，结束后切回配置窗口。
            async with asyncio.timeout(0.5):
                previous = await _shared_client().eval(
                    _CLAIM, 1, cache_key, request_id, digest, str(max(ttl, 3600))
                )
        except Exception as exc:
            raise _reject(503, "idempotency_unavailable", "无法核实幂等键，请使用原键重试") from exc
        if previous:
            prior, signature, status = (
                v.decode() if isinstance(v, bytes) else str(v) for v in previous
            )
            if signature != digest:
                raise _reject(409, "idempotency_conflict", "同一幂等键已绑定不同请求")
            self.original, self.status = prior, status
            raise _reject(409, "idempotency_replay", "已接收该请求，请按原请求号核对结果")
        self.claimed = cache_key

    async def finish(self, request_id: str, status: str) -> None:
        if not self.claimed:
            return
        try:
            async with asyncio.timeout(0.5):
                await _shared_client().eval(
                    _FINISH, 1, self.claimed, request_id, status, str(self.ttl)
                )
        except Exception:
            logger.warning("idempotency status unavailable request_id=%s", request_id)
