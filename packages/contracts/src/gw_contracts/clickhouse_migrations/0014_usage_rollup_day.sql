-- 日汇总写入与清理均成功后才记录，空日也有记录。时区切换需重算。
CREATE TABLE IF NOT EXISTS usage_rollup_day
(
    day Date,
    timezone String,
    stream_synced Bool,
    computed_at DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(computed_at)
ORDER BY day
