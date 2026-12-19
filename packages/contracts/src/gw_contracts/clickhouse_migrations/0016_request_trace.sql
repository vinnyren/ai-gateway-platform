-- call_id 可由客户端指定。同一入口请求内的所有部署尝试各有独立的 attempt_id。
CREATE TABLE IF NOT EXISTS request_trace
(
    kind              LowCardinality(String),
    request_id        String,
    attempt_id        String,
    sequence          UInt32,
    call_id           String,
    hold_id           String DEFAULT '',
    principal_kind    LowCardinality(String),
    principal_id      String,
    token_id          String,
    project_id        String,
    employee_id       String,
    model             LowCardinality(String),
    channel_id        LowCardinality(String),
    target_model      LowCardinality(String),
    upstream_version  LowCardinality(String),
    stream            Bool,
    stage             LowCardinality(String),
    succeeded         Bool,
    error_code        LowCardinality(String),
    occurred_at       DateTime64(3, 'UTC'),
    duration_ms       Nullable(UInt32),
    first_byte_ms     Nullable(UInt32),
    schema_version    UInt16,
    ingested_at       DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(occurred_at)
ORDER BY (toDate(occurred_at), principal_kind, principal_id, request_id, kind, attempt_id)
TTL toDateTime(occurred_at) + INTERVAL 6 MONTH
