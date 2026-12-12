# P1 压测报告（数据面）

| 项 | 内容 |
|----|------|
| 日期 | 2026-12-12 |
| 范围 | 方案 11.1「P1 必须出压测报告」；PoC 假设 #5（多副本限流一致）、#7（插件附加时延）；13.2「Python 数据面性能不足」 |
| 被测 | LiteLLM 1.113.3（`litellm[proxy]`，与派生镜像同版本）＋ `gateway_ext` 插件（结算事件、内容留存入队），PostgreSQL 16，Valkey 7.2；渠道与令牌经管理 API 写入，与门户投影同路径 |
| 工具 | `tools/loadtest/`：负载生成器、假上游、准备脚本、限流一致性检查、插件微基准、套件；集群内运行见 `deploy/k8s/loadtest/` |
| 局限 | **非生产硬件**：4 vCPU Intel Xeon @ 2.1 GHz（单核 `sum(range(10**6))` 12.5 ms，比主流服务器 CPU 慢约 1.5–2 倍）。绝对数字只用于推导单位成本与容量公式，生产硬件上须用集群内套件复测校准 |

## 结论

1. **瓶颈是 LiteLLM 自身请求路径的 Python CPU 开销**，不是数据库、Valkey、日志或插件。单 worker 吃满一个核即饱和（实测 98.8%），这时吞吐只取决于每请求 CPU 成本：
   - 非流式：约 **27 ms CPU / 请求**（单核约 37 QPS）
   - 流式：约 **43 ms ＋ 0.34 ms × 上游分块数**（20 块约 21 QPS，80 块约 14 QPS）
2. **没有可调的配置开关**：关 SpendLogs、改用 Granian、日志降到 ERROR 均无可测改善（±5% 噪声内）。剖析显示开销分散在 FastAPI 中间件栈、路由与限流前置、回调分发与成本计算、流式逐块包装（LiteLLM 内置的 `ResponsesIDSecurity`、`MessageThreadOwnership` 迭代器钩子）与 pydantic 构造上。
3. **水平扩展是线性的**：2 个 worker 恰为 1 个的 2 倍（非流式 70.5 vs 37，流式 38.4 vs 20.8）。所以容量可按核数直接推算，见下文公式。
4. **插件不是问题**：pre-call 钩子 p99 **0.004 ms**（目标 3 ms，假设 #7 成立）；成功回调（构建结算事件与内容记录＋两次 XADD）p50 0.24 ms，在响应返回之后执行，不计入时延；端到端去掉插件只多出约 5% 吞吐。
5. **多副本限流一致（假设 #5 成立）**：两个副本共享 Valkey，令牌 RPM 上限 30 / 300，各发 2 倍 / 1.5 倍请求、200 并发轮流打到两个副本，**每个令牌恰好放行上限数**，无多放、无误拒。
6. **流式长回答的成本是容量规划的主项**。按本机数字，设计上限 2000 QPS（70% 流式、平均 200 块）约需 284 核（主流服务器 CPU 上估计 140–190 核）；设计下限 200 QPS 约需 28 核（估计 14–19 核）。是否可接受、是否启动 ADR-0006 的换数据面退路，须在生产硬件复测后由架构评审决定，本报告不做结论。

## 方法

- **隔离**：LiteLLM 固定在 1 个核（`taskset`），负载生成器、假上游各占其他核，PG 与 Valkey 共享剩余核。
- **假上游**（`fake_upstream.py`）：非流式 200 ms 后返回；流式首块 150 ms，之后每 20 ms 一块，默认 20 块，末尾带 usage。自身在 300 并发下 1468 QPS、p99 217 ms，不构成瓶颈。
- **负载生成器**（`loadgen.py`）：闭环（固定并发，测吞吐上限）与开环（泊松到达率，测给定 QPS 下的时延），流式另测首字时延；预热期不计入。未用 httpx：其连接池在单进程数十个并发连接以上时出现 3–5 s 长尾（同一假上游、同一并发下 httpx p90 2978 ms，aiohttp p90 204 ms），会污染测量。
- **令牌**：40 个门户形状的部门令牌（metadata 含 token_id、department_id 等），分属 4 个带预算的 team，请求轮流使用，插件走真实分支（结算事件、内容入队）。

## 数据

### 单 worker，非流式（上游 200 ms）

| 场景 | 成功 QPS | p50 (ms) | p99 (ms) | 说明 |
|---|---|---|---|---|
| 开环 10 QPS | 9.7 | 241 | 283 | 网关附加约 40 ms |
| 开环 20 QPS | 19.6 | 261 | 347 | 半负载，附加约 60 ms |
| 开环 30 QPS | 31.1 | 425 | 1121 | 接近饱和，排队出现 |
| 闭环 20 并发 | 35.2 | 561 | 736 | |
| 闭环 40 并发 | 38.1 | 1052 | 1298 | 饱和 |
| 闭环 50 并发 | 38.5 | 1298 | 1862 | 饱和，时延随并发线性增长 |

### 单 worker，流式（闭环 40 并发）

| 上游分块数 | 成功 QPS | CPU / 请求 (ms) | 首字 p50 (ms) |
|---|---|---|---|
| 5 | 22.9 | 43.7 | 1305 |
| 20 | 20.8 | 48.1 | 1455 |
| 80 | 14.4 | 69.4 | 1583 |

线性拟合：每请求约 42 ms ＋ 每块约 0.34 ms。饱和时首字时延由排队主导，与上游首字 150 ms 无关；开环 20 QPS 流式时首字 p50 已到 1.1 s，说明单 worker 流式的安全负载在 10 QPS 量级。

### 配置实验（单 worker，闭环 40 并发，非流式）

| 配置 | 成功 QPS |
|---|---|
| 基线（同生产 chart：插件回调、DB 渠道、Valkey 限流） | 38.1 |
| `disable_spend_logs: true` | 37.5 |
| 再去掉插件回调 | 39.4 |
| `--run_granian`（Rust ASGI 服务器，官方 proxy 依赖自带） | 36.4 |
| `LITELLM_LOG=ERROR` | 34.1 |

### 扩展性（2 个 worker 固定在 2 个核）

| 场景 | 1 worker | 2 workers |
|---|---|---|
| 非流式饱和 QPS | 37–38 | 70.5 |
| 流式（20 块）饱和 QPS | 20.8 | 38.4 |

### 插件微基准（`bench_hooks.py`，真实写入 Valkey，5000 次）

| 钩子 | p50 (ms) | p99 (ms) | 是否计入用户时延 |
|---|---|---|---|
| pre-call（留存标记） | 0.001 | 0.004 | 是 |
| 成功回调（提示词 2000 字） | 0.238 | 1.144 | 否，响应返回后执行 |
| 成功回调（提示词 5 万字） | 1.215 | 5.096 | 否 |

### 多副本限流一致性（`ratelimit_check.py`）

| 副本 | 令牌数 | RPM 上限 | 每令牌发送 | 并发 | 每令牌成功 | 结论 |
|---|---|---|---|---|---|---|
| 2 | 10 | 30 | 60 | 50 | 30–30 | 通过 |
| 2 | 4 | 300 | 450 | 200 | 300–300 | 通过 |

## 容量公式

饱和时一个核的吞吐 = 1000 / 每请求 CPU 毫秒。HPA 目标利用率 60%，留出突发余量：

```
所需核数 ≈ QPS × [ (1 − s) × C_ns + s × (C_s + c × N) ] / 1000 / 0.6
  s    流式请求占比          N   平均上游分块数（约等于输出 token 数 / 每块 token 数）
  C_ns 非流式每请求 CPU（本机 27 ms）
  C_s  流式每请求固定 CPU（本机 42 ms）   c  每块 CPU（本机 0.34 ms）
```

本机系数下的示例（主流服务器 CPU 预计约为其 1/1.5–1/2）：

| QPS | 流式占比 | 平均分块 | 所需核数（本机） |
|---|---|---|---|
| 200 | 70% | 200 | 约 28 |
| 500 | 70% | 200 | 约 71 |
| 2000 | 70% | 200 | 约 284 |
| 2000 | 30% | 100 | 约 139 |

系数须在生产硬件上校准：在独立 namespace 部署压测 release，运行 `deploy/k8s/loadtest/run.sh`，场景表里的饱和场景给出每 pod 吞吐，`UPSTREAM_CHUNKS` 设为真实业务的平均分块数。

## 本次落地的调整

- **chart**：LiteLLM CPU request 由 500m 改为 1 核（单 worker 正好吃满一个核），不设 CPU limit（避免 CFS 限流放大尾延迟）；新增按 CPU 的 HPA（默认开启，最少 `litellm.replicas`、最多 30 个副本、目标 60%，扩容快、缩容慢）；`terminationGracePeriodSeconds` 120 s，缩容时让在途流式响应结束。HPA 需要集群装有 metrics-server。
- **CI**：kind 端到端在 helm test 之后跑压测套件冒烟（假上游 → LiteLLM → 插件 → 事件流 → worker 消费，以及两副本限流一致性）；Helm chart 任务校验压测清单。

## 未覆盖

- 生产硬件上的绝对吞吐与系数（需在目标集群运行集群内套件）。
- 真实上游的时序与分块粒度（假上游按固定间隔出块）。
- portal-worker 在高事件速率下的消费能力：集群内套件会报告压测结束时的事件流积压与清零耗时，本机未部署 ClickHouse，未测。
- 内容安全接口的时延与配额（PoC #10，仍待签约厂商账号）。

## 复现

```bash
# 本地（需 PostgreSQL、Valkey 与 litellm[proxy]==1.113.3 环境，见各脚本文档字符串）
uvicorn fake_upstream:app --app-dir tools/loadtest --port 9000 --workers 2 --no-access-log
LITELLM_MASTER_KEY=... python -m gateway_ext.launch --config tools/loadtest/litellm_config.yaml --port 4000
python tools/loadtest/setup_litellm.py --url http://localhost:4000 --master-key ... \
  --upstream http://localhost:9000/v1 --out keys.txt
python tools/loadtest/loadgen.py --url http://localhost:4000 --key-file keys.txt --model fake-chat \
  --concurrency 40 --duration 20
python tools/loadtest/bench_hooks.py

# 集群内（对独立的压测 release，不要对生产 release）
deploy/k8s/loadtest/run.sh -n gateway-loadtest -r lt -o results.jsonl
```
