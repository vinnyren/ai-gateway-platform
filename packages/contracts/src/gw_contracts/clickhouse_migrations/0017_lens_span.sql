-- 只接收允许的 OTel 元数据。保留期按原始事件时间计算，重投不得延长有效期。
CREATE TABLE IF NOT EXISTS lens_span
(
    trace_id String,
    span_id String,
    parent_id String,
    session_ref String,
    operation LowCardinality(String),
    model String,
    tool String,
    started_at DateTime64(3, 'UTC'),
    duration_ms UInt32,
    input_tokens Nullable(UInt64),
    output_tokens Nullable(UInt64),
    cost_micros Nullable(UInt64),
    failed Bool,
    roles Array(String),
    ingested_at DateTime64(6, 'UTC') DEFAULT now64(6)
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(started_at)
ORDER BY (trace_id, span_id)
TTL toDateTime(started_at) + INTERVAL 14 DAY
