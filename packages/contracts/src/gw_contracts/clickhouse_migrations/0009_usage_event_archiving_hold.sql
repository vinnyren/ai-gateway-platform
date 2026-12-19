-- MOVE PARTITION 要求两张表的列、主键、排序键一致，已有暂存分区也保留。
ALTER TABLE usage_event_archiving
    ADD COLUMN IF NOT EXISTS hold_id String,
    MODIFY ORDER BY (principal_kind, principal_id, toDate(occurred_at), call_id, hold_id)
