-- 网关预扣号区分同一客户、同一天、同一调用号的多笔结算。
-- 只在原排序键末尾追加新列，保留原主键；既有行读为空串，不能据此清理 PG。
ALTER TABLE usage_event
    ADD COLUMN IF NOT EXISTS hold_id String,
    MODIFY ORDER BY (principal_kind, principal_id, toDate(occurred_at), call_id, hold_id)
