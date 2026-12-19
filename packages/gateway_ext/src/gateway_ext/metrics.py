"""网关热路径指标（方案 11.1）：预扣结果与计费熔断、内容安全命中率与时延、价目快照版本。

LiteLLM 自带的 Prometheus 回调属于 enterprise（ADR-0007 禁用），这里用自己的计数器，
在插件加载时（hooks 模块导入）开启指标端口。计数只做进程内加法，不碰 IO，不影响热路径时延。

拒绝率 = rate(gw_reserve_total{result!~"ok|plan"}) / rate(gw_reserve_total)。
"""

from prometheus_client import Counter, Gauge, Histogram

from gw_contracts.moderation import Stage

RESERVE = Counter(
    "gw_reserve_total",
    "客户组织预扣结果（ok/plan 为放行，其余为拒绝原因）",
    ["result"],
)
BILLING_CIRCUIT_OPEN = Gauge(
    "gw_billing_circuit_open",
    "计费熔断：结算积压超过阈值时为 1，此时拒绝新的客户组织请求",
)
PRICE_SNAPSHOT_VERSION = Gauge(
    "gw_price_snapshot_version",
    "本副本正在使用的售价快照版本号（各副本应一致）",
)
MODERATION = Counter(
    "gw_moderation_checks_total",
    "内容安全送审结果",
    ["stage", "outcome"],  # outcome: pass / blocked / error
)
MODERATION_SECONDS = Histogram(
    "gw_moderation_seconds",
    "内容安全单次送审耗时",
    ["stage"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.0, 5.0),
)

# 带标签的计数器要等第一次 inc() 才出现，Prometheus 看不到 0→1 的跳变，increase()/rate() 会漏掉
# 第一批事件。已知的标签组合在导入时就建好（值为 0）
RESERVE_RESULTS = (
    "ok",
    "plan",
    "insufficient_quota",
    "token_limit_exceeded",
    "account_inactive",
    "model_not_found",
    "billing_unavailable",
)
for _result in RESERVE_RESULTS:
    RESERVE.labels(_result)
for _stage in Stage:
    MODERATION_SECONDS.labels(_stage.value)
    for _outcome in ("pass", "blocked", "error"):
        MODERATION.labels(_stage.value, _outcome)


TRACE_DROPPED = Counter(
    "gw_trace_dropped_total",
    "入口请求或部署尝试事件构建失败、待发布队列已满或 Valkey 未确认的次数",
)
