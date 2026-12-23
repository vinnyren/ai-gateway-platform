"""客户组织预扣的 Valkey 状态（方案 5.5、ADR-0009）。PG 账本是权威，这里是热路径用的副本。

    gw:acct:<客户组织>   hash  status, gifted, paid, credit（可用授信 = 授信额度 − 已透支）, limit,
                                synced_at（可用金额已扣除未结预扣）
    gw:hold:<预扣 id>     hash  一笔预扣：org, call_id, token, v（价目版本）, tier, amount,
                                gifted / paid / credit（从各来源扣了多少）, at, due（毫秒）,
                                td, tm（余额预扣发生的计费日、月，套餐预扣没有）
    gw:holds:<客户组织>  set   该组织未结的预扣 id
    gw:holds:due          zset  预扣 id → 到期时间（毫秒），回调丢失时由 worker 兜底
    gw:plans:<客户组织>  string 有效的套餐额度桶 JSON（按到期先后）：
                                [{id, models, unit, limit, window, exp}]
    gw:pq:<额度桶>        hash  窗口计数：时间片字段 → 已用量（字段名见 gw_domain.plans）
    gw:toklim:<令牌>      hash  令牌限额 daily / monthly / total（微元，没有限额的令牌没有这个键）
    gw:tokspend:<令牌>    hash  令牌在余额上实际扣的金额：d<日> / m<月> / all
    gw:ctrs:<客户组织>    set   resync 管理的计数键（下次重建时先删掉）

所有读改写都在 Lua 脚本里原子完成：
- reserve：组织须为 active → 依次试有效、覆盖该模型的套餐桶，窗口余量够就整笔记在这个桶上
  （不动余额、不计令牌限额）→ 否则检查令牌限额 → 可用金额（三者之和）不少于预扣额，
  按「赠送 → 实付 → 授信」扣减，并计入令牌的日、月、累计消费
- settle：退回预扣、再按同一顺序扣结算额（超出时有授信记授信，否则实付变负），套餐桶与令牌消费
  按实际值修正，删除预扣；预扣已不在（已结算或被 resync 收掉）或不属于该组织则什么也不做，
  所以重复结算无害
- resync：用 PG 的余额重算副本 = PG 余额 − 仍未结的预扣；PG 已入账的预扣直接收掉。
  套餐桶与令牌消费计数同样整体重建 = PG 已结算的用量 ＋ 仍未结的预扣

预扣 id 由网关生成（不用客户端可指定的 call_id），结算以它为幂等键。
单主库部署（含 Sentinel），脚本里会访问未在 KEYS 中声明的预扣键，不支持 Valkey Cluster。
"""

import json
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import redis.asyncio as redis

from gw_contracts.bundles import BundleEvidence
from gw_contracts.customer_management import (
    BUDGET_CHARGE,
    BUDGET_CHECK,
    BUDGET_GUARD,
    BUDGET_HELPERS,
    BUDGET_SETTLE,
    BUDGET_SYNC,
)
from gw_contracts.point_holds import POINT_CHARGE, POINT_CHECK, POINT_SETTLE, POINT_SYNC
from gw_domain.plans import from_ms, spend_fields

ACCOUNT_PREFIX = "gw:acct:"
HOLD_PREFIX = "gw:hold:"
ORG_HOLDS_PREFIX = "gw:holds:"
DUE_KEY = "gw:holds:due"
PLANS_PREFIX = "gw:plans:"
PLAN_USAGE_PREFIX = "gw:pq:"
TOKEN_LIMIT_PREFIX = "gw:toklim:"
TOKEN_SPEND_PREFIX = "gw:tokspend:"
COUNTERS_PREFIX = "gw:ctrs:"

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
local PQ, SPEND = 'gw:pq:', 'gw:tokspend:'
"""

_RESERVE = (
    _TAKE
    + BUDGET_HELPERS
    + """
-- KEYS: acct hold org_holds due plans toklim tokspend
-- ARGV: hold_id amount org call token v tier now due day_field month_field model est_tokens
if redis.call('EXISTS', KEYS[2]) == 1 then return 'DUPLICATE' end
local a = redis.call('HMGET', KEYS[1], 'status', 'gifted', 'paid', 'credit')
if not a[1] then return 'NO_ACCOUNT' end
-- 逾期停用只把授信降为零（由门户同步），余额仍可用；冻结、关闭等一律拒绝
if a[1] ~= 'active' and a[1] ~= 'overdue_suspended' then return 'INACTIVE' end
local amount, now = tonumber(ARGV[2]), tonumber(ARGV[8])
local base = {'org', ARGV[3], 'call_id', ARGV[4], 'token', ARGV[5], 'v', ARGV[6],
  'tier', ARGV[7], 'member', ARGV[14], 'tags', ARGV[16], 'at', ARGV[8], 'due', ARGV[9]}
local function save(extra)
  for _, x in ipairs(extra) do base[#base + 1] = x end
  redis.call('HSET', KEYS[2], unpack(base))
  redis.call('SADD', KEYS[3], ARGV[1])
  redis.call('ZADD', KEYS[4], ARGV[9], ARGV[1])
end

"""
    + BUDGET_GUARD
    + """
-- 1. 套餐桶：整笔调用落在第一个余量够的桶里
local function slots(size, count, prefix)
  local s, out = math.floor(now / 1000 / size), {}
  for i = 0, count - 1 do out[i + 1] = prefix .. int(s - i) end
  return out
end
local function fields_for(window)
  if window == 'rolling_5h' then return slots(300, 60, 'r') end
  if window == 'weekly_7d' then return slots(3600, 168, 'h') end
  if window == 'daily' then return {ARGV[10]} end
  if window == 'monthly' then return {ARGV[11]} end
  return {'all'}
end
local function covers(models)
  for _, m in ipairs(models) do
    if m == '*' or m == ARGV[12] then return true end
  end
  return false
end
local raw = redis.call('GET', KEYS[5])
if raw then
  for _, b in ipairs(cjson.decode(raw)) do
    if tonumber(b.exp) > now and covers(b.models) then
      local units = amount
      if b.unit == 'tokens' then units = tonumber(ARGV[13])
      elseif b.unit == 'requests' then units = 1 end
      local fields = fields_for(b.window)
      local used = 0
      for _, v in ipairs(redis.call('HMGET', PQ .. b.id, unpack(fields))) do
        used = used + (tonumber(v) or 0)
      end
      if used + units <= tonumber(b.limit) then
        redis.call('HINCRBY', PQ .. b.id, fields[1], int(units))
        count_rates()
        save({'amount', '0', 'gifted', '0', 'paid', '0', 'credit', '0',
          'plan', b.id, 'pfield', fields[1], 'punits', int(units)})
        return {'PLAN', team}
      end
    end
  end
end

"""
    + BUDGET_CHECK
    + """
-- 2. 令牌限额（按余额上实际扣的金额）
local lim = redis.call('HMGET', KEYS[6], 'daily', 'monthly', 'total')
local counted = lim[1] or lim[2] or lim[3]
if counted then
  local spent = redis.call('HMGET', KEYS[7], ARGV[10], ARGV[11], 'all')
  for i = 1, 3 do
    if lim[i] and (tonumber(spent[i]) or 0) + amount > tonumber(lim[i]) then
      return 'TOKEN_LIMIT'
    end
  end
end

"""
    + POINT_CHECK
    + """
-- 3. 余额：赠送 → 实付 → 授信
local g, p, c = tonumber(a[2]), tonumber(a[3]), tonumber(a[4])
if not use_points and g + p + c < amount then return 'INSUFFICIENT' end
"""
    + BUDGET_CHARGE
    + POINT_CHARGE
    + """
local t = take(amount, {g, p, c})
redis.call('HINCRBY', KEYS[1], 'gifted', int(-t[1]))
redis.call('HINCRBY', KEYS[1], 'paid', int(-t[2]))
redis.call('HINCRBY', KEYS[1], 'credit', int(-t[3]))
if counted then
  for _, f in ipairs({ARGV[10], ARGV[11], 'all'}) do redis.call('HINCRBY', KEYS[7], f, ARGV[2]) end
end
-- 预扣未结算时可能启用限额，重建和退差都按原计费日、月处理。
save({'amount', ARGV[2], 'gifted', int(t[1]), 'paid', int(t[2]), 'credit', int(t[3]),
  'td', ARGV[10], 'tm', ARGV[11]})
return {'OK', team}
"""
)

_SETTLE = (
    _TAKE
    + BUDGET_HELPERS
    + """
-- ARGV: hold_id bill org plan_units
local h = redis.call('HMGET', KEYS[2], 'gifted', 'paid', 'credit', 'org', 'amount',
  'plan', 'pfield', 'punits', 'token', 'td', 'tm', 'member', 'at', 'tags',
    'point_holds', 'budget_team', 'centipoints')
if not h[1] then return 0 end
if h[4] ~= ARGV[3] then return 0 end  -- 预扣属于别的组织：不动
redis.call('DEL', KEYS[2])
redis.call('SREM', KEYS[3], ARGV[1])
redis.call('ZREM', KEYS[4], ARGV[1])
local bill = tonumber(ARGV[2])
-- 计数键被 resync 删掉（套餐过期、限额取消）时不再重建
if h[6] and redis.call('EXISTS', PQ .. h[6]) == 1 then
  redis.call('HINCRBY', PQ .. h[6], h[7], int(tonumber(ARGV[4]) - tonumber(h[8])))
end
"""
    + POINT_SETTLE
    + BUDGET_SETTLE
    + """
if h[10] and redis.call('EXISTS', SPEND .. h[9]) == 1 then
  local delta = int(bill - tonumber(h[5]))
  for _, f in ipairs({h[10], h[11], 'all'}) do redis.call('HINCRBY', SPEND .. h[9], f, delta) end
end
if h[15] then return 1 end
local a = redis.call('HMGET', KEYS[1], 'gifted', 'paid', 'credit', 'limit')
if not a[1] then return 1 end  -- 副本不在：等 resync 从 PG 重建
local g = tonumber(a[1]) + tonumber(h[1])
local p = tonumber(a[2]) + tonumber(h[2])
local c = tonumber(a[3]) + tonumber(h[3])
local t, left = take(bill, {g, p, c})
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
    + BUDGET_HELPERS
    + """
-- KEYS: acct org_holds due plans counters
-- ARGV: hold_prefix status gifted paid credit_room limit now plans_json counters_json settled...
local extra = cjson.decode(ARGV[9])
local generation = 'gw:pointsgen:' .. ARGV[10]
if extra.generation and (redis.call('GET',generation) or '0') ~= extra.generation then
  return 0
end
local holds = {}
for _, id in ipairs(redis.call('SMEMBERS', KEYS[2])) do
  local h = redis.call('HMGET', ARGV[1] .. id, 'gifted', 'paid', 'credit', 'plan', 'pfield',
    'punits', 'token', 'td', 'tm', 'amount', 'at', 'member', 'org', 'tags',
    'point_holds', 'budget_team', 'centipoints')
  -- 旧网关在无限额时没有保存 td/tm。修改任何键之前让调用方按预扣时间计算缺失字段。
  if h[1] and not h[4] and extra.limits[h[7]] and (not h[8] or not h[9]) then
    local hour = int(math.floor(tonumber(h[11]) / 3600000))
    if not extra.legacy[hour] then return hour end
    h.legacy = extra.legacy[hour]
  end
  holds[id] = h
end
if extra.generation then redis.call('INCR',generation) end
for i = 11, #ARGV do
  holds[ARGV[i]] = nil
  redis.call('DEL', ARGV[1] .. ARGV[i])
  redis.call('SREM', KEYS[2], ARGV[i])
  redis.call('ZREM', KEYS[3], ARGV[i])
end
local managed = {}
for k, _ in pairs(extra.counters) do managed[k] = true end
for _, k in ipairs(redis.call('SMEMBERS', KEYS[5])) do redis.call('DEL', k) end
redis.call('DEL', KEYS[5])
for k, fields in pairs(extra.counters) do
  redis.call('DEL', k)
  for f, n in pairs(fields) do redis.call('HINCRBY', k, f, int(n)) end
  redis.call('SADD', KEYS[5], k)
end
local function add(k, f, n)
  if managed[k] then redis.call('HINCRBY', k, f, n) end
end
local hg, hp, hc = 0, 0, 0
for id, h in pairs(holds) do
  if h[1] then
    hg = hg + tonumber(h[1]); hp = hp + tonumber(h[2]); hc = hc + tonumber(h[3])
    if h[4] then add(PQ .. h[4], h[5], h[6]) end
    if h.legacy then
      h[8], h[9] = h.legacy[1], h.legacy[2]
      redis.call('HSET', ARGV[1] .. id, 'td', h[8], 'tm', h[9])
    end
    if h[8] then
      for _, f in ipairs({h[8], h[9], 'all'}) do add(SPEND .. h[7], f, h[10]) end
    end
  else
    redis.call('SREM', KEYS[2], id)
  end
end
"""
    + POINT_SYNC
    + BUDGET_SYNC
    + """
for token, l in pairs(extra.limits) do
  local k = 'gw:toklim:' .. token
  redis.call('DEL', k)
  for f, n in pairs(l) do redis.call('HSET', k, f, int(n)) end
  redis.call('SADD', KEYS[5], k)
end
if ARGV[8] == '' then redis.call('DEL', KEYS[4]) else redis.call('SET', KEYS[4], ARGV[8]) end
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
    TOKEN_LIMIT = "TOKEN_LIMIT"  # 超出令牌限额
    PRODUCT_DENIED = "PRODUCT_DENIED"
    CUSTOMER_BUDGET = "CUSTOMER_BUDGET"
    CUSTOMER_RATE = "CUSTOMER_RATE"
    UNATTRIBUTED = "UNATTRIBUTED"
    POINTS = "POINTS"
    POINT_BUDGET = "POINT_BUDGET"
    POINT_LIMIT = "POINT_LIMIT"
    POINT_FROZEN = "POINT_FROZEN"
    POINT_UNAVAILABLE = "POINT_UNAVAILABLE"
    PLAN_BUSY = "PLAN_BUSY"
    PLAN_RATE = "PLAN_RATE"
    PLAN = "PLAN"  # 记在套餐桶上，未动余额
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
    model: str = ""
    est_tokens: int = 0  # 按 token 计量的套餐桶用的估算（输入字节数＋输出上限）
    member_id: str = ""
    attributed: bool = False
    point_units: int = -1
    billing_tags: tuple[str, ...] = ()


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
    plan_bucket_id: str | None = None
    plan_field: str | None = None
    plan_units: int = 0
    point_holds: dict[str, int] | None = None
    addon_first: bool = False
    bundle: BundleEvidence | None = None
    billing_tags: tuple[str, ...] = ()
    budget_team_id: str | None = None
    spend_day_field: str | None = None  # 余额预扣的计费日（套餐或未补齐的旧预扣为空）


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
        result, _ = await self.reserve_with_team(req, now_ms)
        return result

    async def reserve_with_team(
        self, req: HoldRequest, now_ms: int | None = None
    ) -> tuple[ReserveResult, str | None]:
        """同一条原子指令返回预扣结果和团队快照，供迟到事件恢复原归属。"""
        now = _now_ms() if now_ms is None else now_ms
        day, month, _ = spend_fields(from_ms(now))
        result = await self._reserve(
            keys=[
                *self._keys(req.org_id, req.hold_id),
                PLANS_PREFIX + req.org_id,
                TOKEN_LIMIT_PREFIX + req.token_id,
                TOKEN_SPEND_PREFIX + req.token_id,
            ],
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
                day,
                month,
                req.model,
                req.est_tokens,
                req.member_id,
                int(req.attributed),
                json.dumps(sorted(set(req.billing_tags))),
                req.point_units,
            ],
        )
        if isinstance(result, list):
            return ReserveResult(_s(result[0])), _s(result[1]) or None
        return ReserveResult(_s(result)), None

    async def settle(
        self,
        org_id: str,
        hold_id: str,
        bill_micros: int,
        plan_units: int = 0,
        *,
        point_debits: dict[str, int] | None = None,
        point_spend: int = 0,
    ) -> bool:
        """退回预扣并扣结算额（套餐桶按 plan_units 修正）。

        预扣已不在时返回 False（已结算过或已由 resync 收掉）。
        """
        result = await self._settle(
            keys=self._keys(org_id, hold_id),
            args=[
                hold_id,
                bill_micros,
                org_id,
                plan_units,
                json.dumps(point_debits or {}),
                point_spend,
            ],
        )
        return bool(result)

    async def release(self, org_id: str, hold_id: str) -> bool:
        """不扣费地释放预扣（调用确认没有发生）。"""
        return await self.settle(org_id, hold_id, 0)

    async def resync(
        self,
        org_id: str,
        state: AccountState,
        settled_hold_ids: list[str] | tuple[str, ...] = (),
        *,
        plans: list[dict[str, Any]] | None = None,
        plan_usage: dict[str, dict[str, int]] | None = None,
        token_limits: dict[str, dict[str, int]] | None = None,
        token_spend: dict[str, dict[str, int]] | None = None,
        customer: dict[str, Any] | None = None,
        points: dict[str, Any] | None = None,
        generation: str | None = None,
    ) -> bool:
        """用 PG 重建该组织的副本；settled_hold_ids 是 PG 已入账的预扣，一并收掉。

        plans：有效的额度桶 [{id, models, unit, limit, window, exp}]，按到期先后；
        plan_usage：额度桶 id → {窗口字段: PG 已结算用量}，每个有效桶都要有（可为空）；
        token_limits：有限额的令牌 id → {daily/monthly/total: 微元}；
        token_spend：有限额的令牌 id → {d../m../all: PG 已结算金额}。
        仍未结的预扣在脚本里叠加上去。
        """
        counters: dict[str, dict[str, int]] = {}
        for bucket in plans or []:
            counters[PLAN_USAGE_PREFIX + bucket["id"]] = dict(
                (plan_usage or {}).get(bucket["id"], {})
            )
        for token in token_limits or {}:
            counters[TOKEN_SPEND_PREFIX + token] = dict((token_spend or {}).get(token, {}))
        legacy: dict[str, tuple[str, str]] = {}
        extra = {
            "counters": counters,
            "limits": token_limits or {},
            "legacy": legacy,
            "customer": customer or {},
            "points": points or {},
            "generation": generation or False,
        }
        while True:
            result = await self._resync(
                keys=[
                    ACCOUNT_PREFIX + org_id,
                    ORG_HOLDS_PREFIX + org_id,
                    DUE_KEY,
                    PLANS_PREFIX + org_id,
                    COUNTERS_PREFIX + org_id,
                ],
                args=[
                    HOLD_PREFIX,
                    state.status,
                    state.gifted_micros,
                    state.paid_micros,
                    state.credit_room_micros,
                    state.credit_limit_micros,
                    _now_ms(),
                    json.dumps(plans, separators=(",", ":")) if plans else "",
                    json.dumps(extra, separators=(",", ":")),
                    org_id,
                    *settled_hold_ids,
                ],
            )
            if result in (0, 1):
                return bool(result)
            # 北京时间为固定 UTC+8，同一 UTC 小时内的旧预扣共享计费日和月。
            hour = _s(result)
            legacy[hour] = spend_fields(from_ms(int(hour) * 3_600_000))[:2]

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
            billing_tags=tuple(json.loads(h.get("tags", "[]"))),
            due_ms=int(h["due"]),
            plan_bucket_id=h.get("plan"),
            plan_field=h.get("pfield"),
            plan_units=int(h.get("punits", 0)),
            bundle=BundleEvidence.model_validate_json(h["bundle"]) if "bundle" in h else None,
            point_holds=json.loads(h["point_holds"]) if "point_holds" in h else None,
            addon_first=h.get("addon_first") == "1",
            spend_day_field=h.get("td"),
            budget_team_id=h.get("budget_team"),
        )

    async def attach_bundle(self, hold_id: str, evidence: BundleEvidence) -> None:
        if not await self.valkey.eval(
            "if redis.call('EXISTS',KEYS[1])==0 then return 0 end "
            "redis.call('HSET',KEYS[1],'bundle',ARGV[1]);return 1",
            1,
            HOLD_PREFIX + hold_id,
            evidence.model_dump_json(),
        ):
            raise ValueError("组合预扣已释放")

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
