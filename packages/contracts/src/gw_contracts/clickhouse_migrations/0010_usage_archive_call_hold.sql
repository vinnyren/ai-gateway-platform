-- 旧索引只有调用号，无法反推组织和预扣号。保留空值供排查，不将其当作留存证明。
ALTER TABLE usage_archive_call
    ADD COLUMN IF NOT EXISTS principal_id String,
    ADD COLUMN IF NOT EXISTS hold_id String,
    MODIFY ORDER BY (call_id, principal_id, hold_id)
