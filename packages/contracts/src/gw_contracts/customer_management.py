"""门户客户管理投影。身份来自团队和令牌，金额沿用计费预扣的整数微元。"""

from contextvars import ContextVar
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

AUTH_PREFIX = "gw:cm:auth:"
ISOLATION = "gw:cm:isolated"
PENDING = "gw:cm:pending"
RECEIPTS = "gw:cm:receipts"


class PortalIdentity(BaseModel):
    org: str
    member: str
    token: str
    alias: str
    member_alias: str
    team: str | None = None


attribution: ContextVar[PortalIdentity | None] = ContextVar("customer_attribution", default=None)


class Isolation(BaseModel):
    at: int
    reason: Literal["missing_headers", "identity_mismatch", "unknown_key", "invalid_headers"]
    org: str | None = None
    member: str | None = None


class PortalBudgetEvent(BaseModel):
    event: Literal["budget_crossed"]
    scope: Literal["customer_org", "customer_member", "customer_tag"]
    entity_id: str
    org: str
    version: int
    window: str
    spend_micros: int
    budget_micros: int
    timestamp: datetime


# 这些片段与 BillingState 的 reserve、settle、resync 脚本一同执行，避免跨脚本竞态。
# 每个组织/成员对应一个计数键。自然周期按北京时间，期中重置只计入新边界后的预扣。
BUDGET_HELPERS = """
local function subjects(org, member, raw)
  local out = {org, member}
  if raw then
    for _, tag in ipairs(cjson.decode(raw)) do
      out[#out+1] = 'tag:' .. org .. ':' .. tag
    end
  end
  return out
end
local function policy(subject)
  local v = redis.call('GET', 'gw:cm:rule:' .. subject)
  if v then return cjson.decode(v) end
end
local function window(rule, day, month)
  return rule.period == 'daily' and day or month
end
local function notify(subject, org, rule, field, spent, at)
  if not rule.webhook then return end
  local id = 'gw:cm:sent:' .. subject .. ':' .. rule.version .. ':' .. field
  if not redis.call('SET', id, '1', 'EX', 3456000, 'NX') then return end
  local data = cjson.encode({event='budget_crossed', entity_id=subject, org=org,
    scope=(org == subject and 'customer_org' or
      (string.sub(subject,1,4)=='tag:' and 'customer_tag' or 'customer_member')),
    version=rule.version, window=field, spend_micros=int(spent),
    budget_micros=int(rule.cap), timestamp=tonumber(at)})
  redis.call('ZADD', 'gw:cm:pending', at, data)
end
"""

BUDGET_GUARD = """
local member = ARGV[14]
local function isolate(reason)
  redis.call('LPUSH', 'gw:cm:isolated', cjson.encode({
    at=now, reason=reason, org=ARGV[3], member=member}))
  redis.call('LTRIM', 'gw:cm:isolated', 0, 999)
  redis.call('EXPIRE', 'gw:cm:isolated', 2592000)
  return 'UNATTRIBUTED'
end
local strict = redis.call('HGET', KEYS[1], 'require_attribution')
if strict == '1' and ARGV[15] ~= '1' then return isolate('missing_headers') end
if strict and member == '' then return isolate('identity_mismatch') end
local checks = {}
for _, id in ipairs(subjects(ARGV[3], member, ARGV[16])) do
  local rule = policy(id)
  if rule then
    local rate = 'gw:cm:rate:' .. id .. ':' .. int(math.floor(now / 60000))
    if (rule.rpm > 0 and (tonumber(redis.call('HGET', rate, 'r')) or 0) >= rule.rpm)
      or (rule.tpm > 0 and (tonumber(redis.call('HGET', rate, 't')) or 0)
        + tonumber(ARGV[13]) > rule.tpm) then return 'CUSTOMER_RATE' end
    checks[#checks+1] = {id=id, rule=rule, rate=rate}
  end
end
local function count_rates()
  for _, c in ipairs(checks) do
    redis.call('HINCRBY', c.rate, 'r', 1)
    redis.call('HINCRBY', c.rate, 't', ARGV[13])
    redis.call('EXPIRE', c.rate, 120)
  end
end
"""

BUDGET_CHECK = """
for _, c in ipairs(checks) do
  if c.rule.cap > 0 then
    c.key = 'gw:cm:spend:' .. c.id
    c.field = window(c.rule, ARGV[10], ARGV[11])
    local spent = tonumber(redis.call('HGET', c.key, c.field)) or 0
    if spent + amount > c.rule.cap then
      notify(c.id, ARGV[3], c.rule, c.field, spent, now)
      return 'CUSTOMER_BUDGET'
    end
  end
end
"""
BUDGET_CHARGE = """
count_rates()
for _, c in ipairs(checks) do
  if c.key then redis.call('HINCRBY', c.key, c.field, ARGV[2]) end
end
"""

BUDGET_SETTLE = """
if h[10] then
  for _, id in ipairs(subjects(h[4], h[12] or '', h[14])) do
    local rule = policy(id)
    if rule and rule.cap > 0 and tonumber(h[13]) >= rule.reset then
      local field = window(rule, h[10], h[11])
      local key = 'gw:cm:spend:' .. id
      local spent = redis.call('HINCRBY', key, field, int(bill - tonumber(h[5])))
      if spent >= rule.cap and bill > 0 then notify(id, h[4], rule, field, spent, h[13]) end
    end
  end
end
"""

BUDGET_SYNC = """
redis.call('HDEL', KEYS[1], 'require_attribution')
if extra.customer.managed then
  redis.call('HSET', KEYS[1], 'require_attribution', extra.customer.strict and '1' or '0')
end
for digest, identity in pairs(extra.customer.keys or {}) do
  local key = 'gw:cm:auth:' .. digest
  redis.call('SET', key, cjson.encode(identity), 'EX', 120)
  redis.call('SADD', KEYS[5], key)
end
for subject, rule in pairs(extra.customer.rules or {}) do
  local key, spend = 'gw:cm:rule:' .. subject, 'gw:cm:spend:' .. subject
  redis.call('SET', key, cjson.encode(rule))
  redis.call('SADD', KEYS[5], key, spend)
  redis.call('HSET', spend, rule.field, int(rule.spent))
end
for _, h in pairs(holds) do
  if h[1] and h[8] then
    for _, id in ipairs(subjects(h[13] or '', h[12] or '', h[14])) do
      local rule = (extra.customer.rules or {})[id]
      if rule and rule.cap > 0 and tonumber(h[11]) >= rule.reset then
        local field = window(rule, h[8], h[9])
        redis.call('HINCRBY', 'gw:cm:spend:' .. id, field, h[10])
      end
    end
  end
end
"""
