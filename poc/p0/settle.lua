-- 结算退差原型。KEYS[1]=客户组织余额 hash，KEYS[2]=hold:{call_id}，ARGV[1]=实际金额
-- 返回 1 成功，-1 hold 不存在（已结算或已过期，由 worker 走补偿路径）
local held = redis.call('GET', KEYS[2])
if not held then return -1 end
redis.call('HINCRBY', KEYS[1], 'avail', tonumber(held) - tonumber(ARGV[1]))
redis.call('DEL', KEYS[2])
return 1
