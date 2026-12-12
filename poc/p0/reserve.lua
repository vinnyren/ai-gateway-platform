-- 预扣原型（PoC #7/#8）。KEYS[1]=客户组织余额 hash，KEYS[2]=hold:{call_id}
-- ARGV[1]=预扣金额（微元），ARGV[2]=hold TTL 秒
-- 返回 1 成功，0 额度不足；同一 call_id 重复调用幂等返回 1
if redis.call('EXISTS', KEYS[2]) == 1 then return 1 end
local est = tonumber(ARGV[1])
local avail = tonumber(redis.call('HGET', KEYS[1], 'avail') or '0')
local credit = tonumber(redis.call('HGET', KEYS[1], 'credit') or '0')
if avail + credit < est then return 0 end
redis.call('HINCRBY', KEYS[1], 'avail', -est)
redis.call('SET', KEYS[2], est, 'EX', tonumber(ARGV[2]))
return 1
