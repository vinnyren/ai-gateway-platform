"""与现金预扣共用同一 Lua 原子操作，批次单位为次、token 或百分之一点。"""

# 先计算各批次需冻结的额度，不足时整笔回退。调用预算统一按原售价（微元）限制。
POINT_CHECK = """
local point_key = 'gw:points:' .. ARGV[3]
local lots_key = 'gw:lots:' .. ARGV[3]
local point_config = redis.call('GET',point_key)
local reserved, use_points, rpm_key = {}, false, nil
-- 点点批次可拆分，次包和 Token 包只能整笔覆盖，同一预扣不会混用不同单位。
local centipoints = 0
if point_config then
  local cfg = cjson.decode(point_config)
  if cfg.frozen then return 'POINT_FROZEN' end
  if tonumber(ARGV[17]) < 0 then return 'POINT_UNAVAILABLE' end
  -- 套餐过期后不继续套用其兜底链，已续订的下一期按开始时间自动切换
  local rules = cfg
  for _, b in ipairs(cfg.lots) do
    if b.policy and b.start <= now and now < b.exp and covers(b.models) then
      rules = b.policy
      break
    end
  end
  local function cap(field)
    local lim, sku = cfg[field], rules[field]
    if lim == 0 then return sku end
    return sku == 0 and lim or math.min(lim,sku)
  end
  if cap('concurrency') > 0 and redis.call('SCARD',KEYS[3]) >= cap('concurrency') then
    return 'PLAN_BUSY'
  end
  if cap('rpm') > 0 then
    rpm_key = 'gw:planrate:' .. ARGV[3] .. ':' .. int(math.floor(now/60000))
    if (tonumber(redis.call('GET',rpm_key)) or 0) >= cap('rpm') then return 'PLAN_RATE' end
  end
  local need = tonumber(ARGV[17])
  local left = need
  local chain = rules.addon_first and {'addon','plan'} or {'plan','addon'}
  if (rules.fallback == 'points' or rules.fallback == 'points_cash') and
      (cfg.fallback == 'points' or cfg.fallback == 'points_cash') then
    chain[#chain+1] = 'gift'
    chain[#chain+1] = 'paid'
  end
  for _, source in ipairs(chain) do
    for _, b in ipairs(cfg.lots) do
      if left <= 0 then break end
      if b.source == source and b.start <= now and now < b.exp and covers(b.models) then
        local available = tonumber(redis.call('HGET',lots_key,b.id)) or 0
        if b.unit == 'points' and available > 0 then
          local units = math.min(left,available)
          reserved[b.id] = units
          centipoints = centipoints + units
          left = left - units
        elseif b.unit ~= 'points' and left == need then
          local units = b.unit == 'tokens' and tonumber(ARGV[13]) or 1
          if units > 0 and available >= units then
            reserved[b.id] = units
            left = 0
          end
        end
      end
    end
  end
  use_points = left == 0
  if not use_points and ((rules.fallback ~= 'cash' and rules.fallback ~= 'points_cash')
      or (cfg.fallback ~= 'cash' and cfg.fallback ~= 'points_cash')) then
    return 'POINT_LIMIT'
  end
  if rules.addon_first then base[#base+1]='addon_first';base[#base+1]='1' end
end
"""

POINT_CHARGE = """
if rpm_key then
  redis.call('INCR',rpm_key)
  redis.call('EXPIRE',rpm_key,120)
end
if use_points then
  for k,v in pairs(reserved) do redis.call('HINCRBY',lots_key,k,int(-v)) end
  if counted then
    for _,f in ipairs({ARGV[10],ARGV[11],'all'}) do redis.call('HINCRBY',KEYS[7],f,ARGV[2]) end
  end
  save({'amount',ARGV[2],'gifted','0','paid','0','credit','0','td',ARGV[10],
        'tm',ARGV[11],'point_holds',cjson.encode(reserved),'centipoints',int(centipoints)})
  return {'POINTS', team}
end
"""

POINT_SETTLE = """
local charged_points = 0
if h[15] then
  local debits = cjson.decode(ARGV[5])
  if tonumber(h[17]) and tonumber(h[17]) > 0 then
    for _,v in pairs(debits) do charged_points = charged_points + v end
  end
  local k = 'gw:lots:' .. h[4]
  if redis.call('EXISTS',k) == 1 then
    for id,v in pairs(cjson.decode(h[15])) do redis.call('HINCRBY',k,id,int(v)) end
    for id,v in pairs(debits) do redis.call('HINCRBY',k,id,int(-v)) end
  end
  redis.call('INCR','gw:pointsgen:' .. h[4])
  bill = tonumber(ARGV[6])
end
"""

POINT_SYNC = """
local k, cfg = 'gw:lots:' .. ARGV[10], 'gw:points:' .. ARGV[10]
redis.call('DEL', k, cfg)
if extra.points.enabled then
  for _, b in ipairs(extra.points.lots) do
    redis.call('HSET', k, b.id, int(b.available))
  end
  for _,h in pairs(holds) do
    if h[15] then
      for id,v in pairs(cjson.decode(h[15])) do redis.call('HINCRBY',k,id,int(-v)) end
    end
  end
  redis.call('SET',cfg,cjson.encode(extra.points))
end
"""
