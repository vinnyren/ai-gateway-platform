-- 审计日志副本（选型方案 P1 验收「审计入 ClickHouse」、方案 12 留存「审计日志 3 年」）。
-- 权威记录与哈希链在门户 PostgreSQL（append-only，方案 5.11）；portal_worker 按 id 增量复制到这里，
-- 供长期留存与大范围检索分析。行内保留 prev_hash / hash，可独立复算校验。
-- 复制至少一次，ReplacingMergeTree 按 id 去重。
CREATE TABLE IF NOT EXISTS audit_log
(
    id UInt64,
    occurred_at DateTime64(6, 'UTC'),
    actor String,
    realm LowCardinality(String),
    action LowCardinality(String),
    resource_type LowCardinality(String),
    resource_id String,
    before Nullable(String),
    after Nullable(String),
    request_id Nullable(String),
    note Nullable(String),
    prev_hash String,
    hash String
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(occurred_at)
ORDER BY id
TTL toDateTime(occurred_at) + INTERVAL 3 YEAR
