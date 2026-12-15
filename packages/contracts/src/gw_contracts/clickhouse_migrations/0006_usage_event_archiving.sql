-- 归档暂存表（方案 11.3）：archive-usage 先用 MOVE PARTITION 把要归档的月份分区整体移到这里，
-- 隔开仍在写入的 usage_event，再导出、核对、删除；中途失败时分区留在这里，下次接着做。
-- MOVE PARTITION 要求结构、分区键、排序键、引擎完全一致：usage_event 改结构时这里必须同步。
CREATE TABLE IF NOT EXISTS usage_event_archiving
(
    call_id            String,
    occurred_at        DateTime64(3, 'UTC'),
    principal_kind     LowCardinality(String),
    principal_id       String,
    token_id           String,
    project_id         String DEFAULT '',
    employee_id        String DEFAULT '',
    model              LowCardinality(String),
    channel_id         LowCardinality(String),
    input_tokens       UInt64,
    cache_read_tokens  UInt64,
    cache_write_tokens UInt64,
    output_tokens      UInt64,
    reasoning_tokens   UInt64,
    cost_micros        Int64,
    bill_micros        Nullable(Int64),
    response_cost      Nullable(Float64),
    price_version      Nullable(UInt32),
    succeeded          Bool,
    usage_source       LowCardinality(String),
    schema_version     UInt16,
    ingested_at        DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(occurred_at)
ORDER BY (principal_kind, principal_id, toDate(occurred_at), call_id)
