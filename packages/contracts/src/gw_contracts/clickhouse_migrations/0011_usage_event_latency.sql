-- 旧事件没有时间戳，空值与实测 0 毫秒分开统计。
ALTER TABLE usage_event
    ADD COLUMN IF NOT EXISTS duration_ms Nullable(UInt32),
    ADD COLUMN IF NOT EXISTS first_byte_ms Nullable(UInt32),
    ADD COLUMN IF NOT EXISTS cost_reported Bool DEFAULT (cost_micros != 0 OR isNotNull(response_cost))
