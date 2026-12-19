-- 缺报不能当成免费调用。旧日汇总尚未从完整明细重算时，NULL 表示未知。
ALTER TABLE usage_daily ADD COLUMN IF NOT EXISTS cost_missing_calls Nullable(UInt64)
