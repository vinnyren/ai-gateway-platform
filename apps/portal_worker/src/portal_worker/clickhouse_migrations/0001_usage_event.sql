-- 用量明细（方案 5.15、7）。内外同源：同一张表既有成本（cost_micros，按渠道成本价）
-- 也有售价（bill_micros，客户组织调用由 worker 按价目表重算；部门调用为空）。
-- 以 call_id 去重：ReplacingMergeTree 按排序键合并重复行，排序键中的其他列都由
-- 事件本身决定，同一 call_id 重复投递时取值相同。查询明细时用 FINAL 或按 call_id 聚合。
CREATE TABLE IF NOT EXISTS usage_event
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
