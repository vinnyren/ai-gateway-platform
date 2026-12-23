-- MOVE PARTITION 要求暂存表与 usage_event 的列结构一致。
ALTER TABLE usage_event_archiving
    ADD COLUMN IF NOT EXISTS duration_ms Nullable(UInt32),
    ADD COLUMN IF NOT EXISTS first_byte_ms Nullable(UInt32),
    ADD COLUMN IF NOT EXISTS cost_reported Bool DEFAULT (cost_micros != 0 OR isNotNull(response_cost))
