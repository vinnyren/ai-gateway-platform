"""客户组织预扣的 Valkey 状态（方案 5.5、ADR-0009）。PG 账本是权威，这里是热路径用的副本。

    gw:acct:<客户组织>   hash  status, gifted, paid, credit（可用授信 = 授信额度 − 已透支）, limit,
                                synced_at（可用金额已扣除未结预扣）
    gw:hold:<预扣 id>     hash  一笔预扣：org, call_id, token, v（价目版本）, tier, amount,
                                gifted / paid / credit（从各来源扣了多少）, at, due（毫秒）
    gw:holds:<客户组织>  set   该组织未结的预扣 id
    gw:holds:due          zset  预扣 id → 到期时间（毫秒），回调丢失时由 worker 兜底

所有读改写都在 Lua 脚本里原子完成：
- reserve：组织须为 active，可用金额（三者之和）不少于预扣额，按「赠送 → 实付 → 授信」扣减
- settle：退回预扣、再按同一顺序扣结算额（超出时有授信记授信，否则实付变负），删除预扣；
  预扣已不在（已结算或被 resync 收掉）或不属于该组织则什么也不做，所以重复结算无害
- resync：用 PG 的余额重算副本 = PG 余额 − 仍未结的预扣；PG 已入账的预扣直接收掉

预扣 id 由网关生成（不用客户端可指定的 call_id），结算以它为幂等键。
单主库部署（含 Sentinel），脚本里会访问未在 KEYS 中声明的预扣键，不支持 Valkey Cluster。
"""

import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import redis.asyncio as redis

ACCOUNT_PREFIX = "gw:acct:"
HOLD_PREFIX = "gw:hold:"
ORG_HOLDS_PREFIX = "gw:holds:"
DUE_KEY = "gw:holds:due"

_TAKE = """
-- 从正值来源依次扣 amount，返回各来源扣减额
local function take(amount, sources)
  local out = {}
  for i, available in ipairs(sources) do
    local t = math.min(amount, math.max(available, 0))
    out[i] = t
    amount = amount - t
  end
  return out, amount
end
local function int(x) return string.format('%d', x) end
"""

_RESERVE = (
    _TAKE
    + """
if redis.call('EXISTS', KEYS[2]) == 1 then return 'DUPLICATE' end
local a = redis.call('HMGET', KEYS[1], 'status', 'gifted', 'paid', 'credit')
if not a[1] then return 'NO_ACCOUNT' end
if a[1] ~= 'active' then return 'INACTIVE' end
local g, p, c = tonumber(a[2]), tonumber(a[3]), tonumber(a[4])
local amount = tonumber(ARGV[2])
if g + p + c < amount then return 'INSUFFICIENT' end
local t = take(amount, {g, p, c})
redis.call('HINCRBY', KEYS[1], 'gifted', int(-t[1]))
redis.call('HINCRBY', KEYS[1], 'paid', int(-t[2]))
redis.call('HINCRBY', KEYS[1], 'credit', int(-t[3]))
redis.call('HSET', KEYS[2], 'org', ARGV[3], 'call_id', ARGV[4], 'token', ARGV[5], 'v', ARGV[6],
  'tier', ARGV[7], 'amount', ARGV[2], 'gifted', int(t[1]), 'paid', int(t[2]),
  'credit', int(t[3]), 'at', ARGV[8], 'due', ARGV[9])
redis.call('SADD', KEYS[3], ARGV[1])
redis.call('ZADD', KEYS[4], ARGV[9], ARGV[1])
return 'OK'
"""
)

_SETTLE = (
    _TAKE
    + """
local h = redis.call('HMGET', KEYS[2], 'gifted', 'paid', 'credit', 'org')
if not h[1] then return 0 end
if h[4] ~= ARGV[3] then return 0 end  -- 预扣属于别的组织：不动
redis.call('DEL', KEYS[2])
redis.call('SREM', KEYS[3], ARGV[1])
redis.call('ZREM', KEYS[4], ARGV[1])
local a = redis.call('HMGET', KEYS[1], 'gifted', 'paid', 'credit', 'limit')
if not a[1] then return 1 end  -- 副本不在：等 resync 从 PG 重建
local g = tonumber(a[1]) + tonumber(h[1])
local p = tonumber(a[2]) + tonumber(h[2])
local c = tonumber(a[3]) + tonumber(h[3])
local t, left = take(tonumber(ARGV[2]), {g, p, c})
if left > 0 then
  if tonumber(a[4]) > 0 then t[3] = t[3] + left else t[2] = t[2] + left end
end
redis.call('HSET', KEYS[1], 'gifted', int(g - t[1]), 'paid', int(p - t[2]),
  'credit', int(c - t[3]))
return 1
"""
)

_RESYNC = (
    _TAKE
    + """
for i = 8, #ARGV do
  redis.call('DEL', ARGV[1] .. ARGV[i])
  redis.call('SREM', KEYS[2], ARGV[i])
  redis.call('ZREM', KEYS[3], ARGV[i])
end
local hg, hp, hc = 0, 0, 0
for _, id in ipairs(redis.call('SMEMBERS', KEYS[2])) do
  local h = redis.call('HMGET', ARGV[1] .. id, 'gifted', 'paid', 'credit')
  if h[1] then
    hg = hg + tonumber(h[1]); hp = hp + tonumber(h[2]); hc = hc + tonumber(h[3])
  else
    redis.call('SREM', KEYS[2], id)
  end
end
redis.call('HSET', KEYS[1], 'status', ARGV[2], 'gifted', int(tonumber(ARGV[3]) - hg),
  'paid', int(tonumber(ARGV[4]) - hp), 'credit', int(tonumber(ARGV[5]) - hc),
  'limit', ARGV[6], 'synced_at', ARGV[7])
return 1
"""
)


class ReserveResult(StrEnum):
    OK = "OK"
    NO_ACCOUNT = "NO_ACCOUNT"  # 副本尚未建立（新开户、Valkey 被清空），等 resync
    INACTIVE = "INACTIVE"  # 未开户、冻结、逾期停用、已关闭
    INSUFFICIENT = "INSUFFICIENT"
    DUPLICATE = "DUPLICATE"  # 预扣 id 重复（不应发生）


@dataclass(frozen=True, slots=True)
class HoldRequest:
    hold_id: str
    org_id: str
    call_id: str
    token_id: str
    price_version: int
    tier: str
    amount_micros: int
    timeout_s: int


@dataclass(frozen=True, slots=True)
class Hold:
    hold_id: str
    org_id: str
    call_id: str
    token_id: str
    price_version: int
    tier: str
    amount_micros: int
    gifted_micros: int
    paid_micros: int
    credit_micros: int
    created_ms: int
    due_ms: int


@dataclass(frozen=True, slots=True)
class AccountState:
    """PG 侧的客户视角余额。credit_room = 授信额度 − 已透支，可以为负。"""

    status: str
    gifted_micros: int
    paid_micros: int
    credit_room_micros: int
    credit_limit_micros: int


def _s(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def _now_ms() -> int:
    return int(time.time() * 1000)


class BillingState:
    def __init__(self, valkey: "redis.Redis") -> None:
        self.valkey = valkey
        self._reserve = valkey.register_script(_RESERVE)
        self._settle = valkey.register_script(_SETTLE)
        self._resync = valkey.register_script(_RESYNC)

    @staticmethod
    def _keys(org_id: str, hold_id: str) -> list[str]:
        return [
            ACCOUNT_PREFIX + org_id,
            HOLD_PREFIX + hold_id,
            ORG_HOLDS_PREFIX + org_id,
            DUE_KEY,
        ]

    async def reserve(self, req: HoldRequest, now_ms: int | None = None) -> ReserveResult:
        now = _now_ms() if now_ms is None else now_ms
        result = await self._reserve(
            keys=self._keys(req.org_id, req.hold_id),
            args=[
                req.hold_id,
                req.amount_micros,
                req.org_id,
                req.call_id,
                req.token_id,
                req.price_version,
                req.tier,
                now,
                now + req.timeout_s * 1000,
            ],
        )
        return ReserveResult(_s(result))

    async def settle(self, org_id: str, hold_id: str, bill_micros: int) -> bool:
        """退回预扣并扣结算额。预扣已不在时返回 False（已结算过或已由 resync 收掉）。"""
        result = await self._settle(
            keys=self._keys(org_id, hold_id), args=[hold_id, bill_micros, org_id]
        )
        return bool(result)

    async def release(self, org_id: str, hold_id: str) -> bool:
        """不扣费地释放预扣（调用确认没有发生）。"""
        return await self.settle(org_id, hold_id, 0)

    async def resync(
        self, org_id: str, state: AccountState, settled_hold_ids: list[str] | tuple[str, ...] = ()
    ) -> None:
        """用 PG 余额重建副本；settled_hold_ids 是 PG 已入账的预扣，一并收掉。"""
        await self._resync(
            keys=[ACCOUNT_PREFIX + org_id, ORG_HOLDS_PREFIX + org_id, DUE_KEY],
            args=[
                HOLD_PREFIX,
                state.status,
                state.gifted_micros,
                state.paid_micros,
                state.credit_room_micros,
                state.credit_limit_micros,
                _now_ms(),
                *settled_hold_ids,
            ],
        )

    async def hold(self, hold_id: str) -> Hold | None:
        raw = await self.valkey.hgetall(HOLD_PREFIX + hold_id)
        if not raw:
            return None
        h = {_s(k): _s(v) for k, v in raw.items()}
        return Hold(
            hold_id=hold_id,
            org_id=h["org"],
            call_id=h["call_id"],
            token_id=h["token"],
            price_version=int(h["v"]),
            tier=h["tier"],
            amount_micros=int(h["amount"]),
            gifted_micros=int(h["gifted"]),
            paid_micros=int(h["paid"]),
            credit_micros=int(h["credit"]),
            created_ms=int(h["at"]),
            due_ms=int(h["due"]),
        )

    async def open_holds(self, org_id: str) -> list[str]:
        members = await self.valkey.smembers(ORG_HOLDS_PREFIX + org_id)
        return sorted(_s(m) for m in members)

    async def due_holds(self, now_ms: int | None = None, limit: int = 100) -> list[str]:
        now = _now_ms() if now_ms is None else now_ms
        ids = await self.valkey.zrangebyscore(DUE_KEY, "-inf", now, start=0, num=limit)
        return [_s(i) for i in ids]

    async def account(self, org_id: str) -> dict[str, int | str] | None:
        raw = await self.valkey.hgetall(ACCOUNT_PREFIX + org_id)
        if not raw:
            return None
        out: dict[str, int | str] = {}
        for k, v in raw.items():
            key, value = _s(k), _s(v)
            out[key] = value if key == "status" else int(value)
        return out


async def billing_lag(valkey: "redis.Redis", stream: str, group: str) -> int | None:
    """结算消费组尚未读取的事件数（XINFO GROUPS 的 lag）；组不存在或无法计算时为 None。"""
    try:
        groups: Any = await valkey.xinfo_groups(stream)
    except redis.ResponseError:
        return None  # 流还不存在
    for g in groups:
        info = {_s(k): v for k, v in g.items()}
        if _s(info.get("name")) == group:
            lag = info.get("lag")
            return None if lag is None else int(lag)
    return None
