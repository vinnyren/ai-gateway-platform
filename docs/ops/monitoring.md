# 监控：指标、告警与看板

对应方案 §11.1「可观测」。网关（LiteLLM 插件）、portal-api、portal-worker 各自在 `monitoring.port`（默认 9100）暴露 Prometheus `/metrics`。指标端口只在 Pod 上，不进 Service 与 Ingress，外部访问不到。

LiteLLM 自带的 Prometheus 回调属于 enterprise（ADR-0007 禁用），网关指标由 `gateway_ext` 自己计数。

## 开启

chart 默认只开指标端口。采集、告警与看板依赖 Prometheus Operator 与 Grafana 看板 sidecar（kube-prometheus-stack 自带），按需打开：

```yaml
monitoring:
  podMonitor:
    enabled: true
    labels: { release: kube-prometheus-stack }   # 按 Prometheus 的 podMonitorSelector
  rules:
    enabled: true
    labels: { release: kube-prometheus-stack }   # 按 Prometheus 的 ruleSelector
  dashboards:
    enabled: true                                # ConfigMap 带 grafana_dashboard: "1"
```

告警阈值都在 `monitoring.rules` 下，可按实例调整。

## 指标

| 指标 | 来源 | 含义 |
|------|------|------|
| `gw_reserve_total{result}` | 网关 | 客户组织预扣结果。`ok` / `plan` 为放行，其余为拒绝原因（`insufficient_quota`、`token_limit_exceeded`、`account_inactive`、`model_not_found`、`billing_unavailable`） |
| `gw_billing_circuit_open` | 网关 | 计费熔断：结算积压超过 `GATEWAY_BILLING_MAX_LAG` 时为 1 |
| `gw_price_snapshot_version` | 网关 | 本副本使用的售价快照版本 |
| `gw_moderation_checks_total{stage,outcome}` | 网关 | 内容安全送审结果：`pass` / `blocked` / `error` |
| `gw_moderation_seconds{stage}` | 网关 | 内容安全单次送审耗时（直方图） |
| `gw_trace_dropped_total` | 网关 | 请求或部署尝试事件构建失败、超过待发布上限或 Valkey 未确认。出现增长时应核对[观测覆盖范围](model-insights.md#请求与部署尝试)，未确认的事件可能已经写入 |
| `gw_stream_lag{stream}`、`gw_stream_pending{stream}` | worker | 消费组未读、已读未确认的消息数，每 15 秒采样。`content_events` 的积压即内容归档积压 |
| `gw_stream_written_total`、`gw_stream_dead_letters_total`、`gw_stream_failures_total` | worker | 写入条数、死信条数、消费循环失败次数（按流） |
| `gw_settlement_delay_seconds` | worker | 客户组织调用发生到结算入账的耗时（直方图） |
| `gw_cost_compared_total`、`gw_cost_deviation_total` | worker | 渠道有成本价时，自有价目复算的成本与 LiteLLM `response_cost` 的比对笔数、相差超过 5% 的笔数（价目偏差，D3） |
| `gw_http_requests_total{method,route,status}`、`gw_http_request_seconds` | portal-api | 门户接口请求数与耗时，按路由模板计（不含 id） |
| `gw_job_last_success_timestamp_seconds{task}`、`gw_job_last_finished_timestamp_seconds{task}`、`gw_job_last_exit_code{task}` | portal-api | 定时任务最近一次的成功时间、结束时间、退出码 |
| `gw_reconcile_differences{task}`、`gw_reconcile_difference_micros{task}` | portal-api | 对账任务（`reconcile-ledger`、`reconcile-payments`）最近一次的差异条数与差额 |

定时任务跑完就退出，抓不到它们自己的指标。所以每个任务结束时把结果写进门户库的 `maintenance_run` 表（迁移 0020，`gw_contracts.job_runs`），portal-api 每 30 秒读出来。写表失败只记日志，不改变任务的退出码。`shred-content` 的销毁演练记为 `shred-content-drill`，不冒充例行任务的成功。

## 告警

| 告警 | 级别 | 触发 |
|------|------|------|
| GatewayBillingCircuitOpen | critical | 计费熔断打开超过 1 分钟 |
| GatewayBillingUnavailable | critical | 因计费不可用被拒的比例超过 `billingUnavailableRatio` |
| GatewayRejectRatioHigh | warning | 全部拒绝占比超过 `rejectRatio`，持续 15 分钟 |
| GatewayPriceSnapshotDiverged | warning | 各副本的售价快照版本不一致超过 10 分钟 |
| ModerationErrorRatioHigh | critical | 内容安全送审失败率超过 `moderationErrorRatio` |
| ModerationInputSlow | warning | 输入审核 P99 超过 `moderationInputP99Seconds` |
| StreamBacklogHigh | warning | 任一流积压超过 `streamBacklog` |
| StreamDeadLetters | warning | 15 分钟内出现死信 |
| StreamConsumerFailing | warning | 10 分钟内消费循环失败超过 3 次 |
| SettlementDelayHigh | warning | 结算延迟 P95 超过 `settlementDelayP95Seconds` |
| CostDeviationHigh | warning | 价目偏差笔数占比超过 `costDeviationRatio`，持续 1 小时 |
| Portal5xxRatioHigh | warning | 门户接口 5xx 占比超过 `portal5xxRatio` |
| ReconcileDifference | critical | 对账任务最近一次差异条数或差额不为零 |
| MaintenanceJobFailed | warning | 定时任务最近一次退出码不为零 |
| MaintenanceJobStale | warning | `jobStaleness` 中列出的任务超过时限没有成功 |

`MaintenanceJobStale` 只看任务成功过之后：新装实例上某个任务还没跑过时不会告警，上线验收时确认看板「定时任务最近一次运行」表里各任务都已出现。

## 校验

CI（Helm chart 任务）打开全部监控资源渲染，并：

- 断言三类工作负载都有名为 `metrics` 的 9100 端口
- `promtool check rules` 校验全部告警表达式
- `promtool test rules`（`deploy/helm/gateway-platform/ci/rules-test.yaml`）验证计费熔断、对账差异、任务停摆三条告警的触发时机
- 看板 JSON 可解析
- 默认值不渲染 PodMonitor 与 PrometheusRule，没有 Prometheus Operator 的集群照常安装

LiteLLM 派生镜像的冒烟测试（`deploy/litellm/smoke_test.sh` 第 9 步）检查网关指标端口能访问、指标齐全。
