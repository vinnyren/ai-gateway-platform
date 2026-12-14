-- 用量明细归档记录（方案 11.3）：每归档一次一个月份分区一行，指向对象存储中的归档前缀。
-- 同一月份因迟到事件再次归档时前缀不同，不覆盖此前的归档。
CREATE TABLE IF NOT EXISTS usage_archive
(
    month UInt32,
    prefix String,
    rows UInt64,
    days UInt16,
    archived_at DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(archived_at)
ORDER BY (month, prefix)
