-- 用量日汇总：成本分摊报表的预聚合（方案 5.15）。
-- 由 portal_worker 周期性从 usage_event FINAL 重算最近几天后整组写入，ReplacingMergeTree 按
-- 维度键保留 computed_at 最新的一行，因此重算幂等，且不受用量明细至少一次投递的重复影响。
-- day 按报表时区（WORKER_REPORT_TIMEZONE，默认 Asia/Shanghai）切分；更改时区须重算全部历史。
CREATE TABLE IF NOT EXISTS usage_daily
(
    day Date,
    principal_kind LowCardinality(String),
    principal_id String,
    project_id String,
    token_id String,
    employee_id String,
    model LowCardinality(String),
    channel_id LowCardinality(String),
    calls UInt64,
    failed_calls UInt64,
    input_tokens UInt64,
    cache_read_tokens UInt64,
    cache_write_tokens UInt64,
    output_tokens UInt64,
    reasoning_tokens UInt64,
    cost_micros Int64,
    computed_at DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(computed_at)
PARTITION BY toYYYYMM(day)
ORDER BY (principal_kind, principal_id, day, project_id, token_id, model, channel_id)
