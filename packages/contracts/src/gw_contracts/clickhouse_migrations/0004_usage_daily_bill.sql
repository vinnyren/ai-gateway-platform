-- 日汇总加售价（方案 11.3）：明细 13 个月后归档转冷存储，库内只留日聚合，客户组织的消费金额
-- 也要随聚合保留。部门调用的 bill_micros 为空，按 0 计。升级后用 rollup-usage --since 回补历史。
ALTER TABLE usage_daily ADD COLUMN IF NOT EXISTS bill_micros Int64 DEFAULT 0 AFTER cost_micros
