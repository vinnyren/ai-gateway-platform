-- 已归档的客户组织调用（方案 11.3）：明细移出 ClickHouse 后，门户清理 PG 结算明细前仍要能确认
-- 某个调用已有留存（例如长期套餐的用量在 PG 里比 13 个月留得更久）。
CREATE TABLE IF NOT EXISTS usage_archive_call
(
    call_id String,
    month UInt32
)
ENGINE = ReplacingMergeTree
ORDER BY call_id
