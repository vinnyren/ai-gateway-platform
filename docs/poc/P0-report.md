# P0 PoC 报告（本地可验证部分）

| 项 | 内容 |
|----|------|
| 日期 | 2026-12-12 |
| 对应 | 开发技术方案 v1.1 第 13.1 节 PoC 清单 |
| 环境 | LiteLLM 1.113.3（pip 安装，与派生镜像同版本）、PostgreSQL 16、Valkey 7.2.14（apt；ADR-0002 目标为 Valkey 8，待复测）、4 vCPU 沙箱 |
| 上游 | 自写假上游 `poc/p0/fake_upstream.py`：OpenAI 兼容，流式每句 0.2 s，末尾带 usage（含 `cached_tokens`、`reasoning_tokens`） |
| 代码 | `poc/p0/`：探针钩子、假上游、预扣/结算 Lua 原型、压测脚本 |

## 结论一览

| # | 假设 | 结论 | 对方案的影响 |
|---|------|------|--------------|
| 1 | 钩子抛异常可控制状态码与错误体 | ✅ 成立，须用 `ProxyException` | 5.4 节写明用法 |
| 2 | 回调可取得完整 usage | ⚠️ 假上游下成立；真实 8 家上游**未测** | 需开放网络与 API Key |
| 3 | 断连后回调带已产生 usage | ⚠️ 有回调，但 usage 是 LiteLLM **本地估算** | 结算事件须标注 usage 来源 |
| 4 | 钩子内可读令牌 metadata | ✅ 成立 | 无 |
| 5 | 多副本限流计数一致 | ✅ 成立（2 实例共用 Valkey） | 无 |
| 6 | 所用能力无许可证可用 | ❌ **`/global/spend/report` 是 Enterprise 功能** | 6.4 节更正数据来源 |
| 7 | 插件附加时延 P99 < 3 ms | ✅ 插件对吞吐无可测影响；❗ LiteLLM 本身吞吐偏低 | 性能风险上调，P1 须在生产规格硬件复测 |
| 8 | 预扣 Lua 在 Valkey 上行为正确 | ✅ 成立（7.2） | Valkey 8 复测 |
| 9 | 流式可按句截断 | ⚠️ 能截断，但**截断后的调用对 LiteLLM 完全不可见** | 插件须自行产出结算事件；需决策（见文末） |
| 10 | 内容安全接口时延 | ⏸ 未测 | 需云厂商账号 |

## 逐项记录

### #1 钩子返回码与错误体

| 抛出方式 | HTTP | 响应体 |
|----------|------|--------|
| `fastapi.HTTPException(402, detail={...})` | 402 | `type` 被改写为 `invalid_request_error`，我方 `insufficient_quota` 被挪进 `provider_specific_fields` |
| `litellm.proxy._types.ProxyException(message, type="insufficient_quota", param=None, code=402)` | 402 | `{"error":{"message":"余额不足","type":"insufficient_quota","param":null,"code":"402"}}`，与 OpenAI 错误形状一致 |
| 普通 `ValueError` | 500 | `internal_server_error` |

流式请求被拒时同样返回 402 与相同错误体（在发出任何 SSE 之前）。被钩子拒绝的请求会触发 `async_log_failure_event` 并在 SpendLogs 写一条 `failure`、0 token 记录；普通 `ValueError` 不触发失败回调。

**结论**：用 `ProxyException`。`code` 在响应体里是字符串 `"402"`。

### #2 usage 字段（部分）

假上游返回 `prompt_tokens=50, completion_tokens=100, cached_tokens=20, reasoning_tokens=7`：

- 非流式、流式（客户端要或不要 `include_usage`）三种情况，成功回调中的 `standard_logging_object.metadata.usage_object` 都完整带有缓存与推理 token。客户端不要 usage 时 LiteLLM 仍会向上游要。
- `response_cost` 按 `model_info` 单价计算，未对缓存 token 打折（未配置缓存价）。
- OpenAI 文档口径下 `completion_tokens` 已包含 `reasoning_tokens`（本 PoC 的假上游无法验证这一点）。`gw_domain.pricing.Usage` 要求字段互不重叠，适配器须按各上游口径归一化（OpenAI 口径为 `output = completion − reasoning`），这一点必须在真实上游上逐家确认。

真实上游各家字段差异**未验证**：本会话网络不允许访问模型 API。

### #3 客户端中途断开

客户端 0.7 s 后断开（已收 4 句）：成功回调**会触发**，SpendLogs 有记录，但 usage 为 `prompt=8, completion=28`，是 LiteLLM 按已下发内容本地估算的（上游实际 `prompt=50`），缓存与推理 token 为 0。

**结论**：断连调用的计费基于估算值。结算事件须带 `usage_source: upstream | estimated` 字段，估算类单独进对账报表。

### #4 钩子内读取主体信息

`async_pre_call_hook` 的 `user_api_key_dict` 直接带 `metadata`（令牌 metadata）、`team_id`、`team_metadata`；`data["litellm_call_id"]` 存在。成功回调中令牌 metadata 位于 `kwargs["litellm_params"]["metadata"]["user_api_key_metadata"]`（`standard_logging_object.metadata` 中对应字段名为 `user_api_key_auth_metadata`）。均无需查库。

### #5 #8 多实例限流与 Valkey

两个 LiteLLM 实例（`router_settings.redis_host` 指向 Valkey 7.2），令牌 `rpm_limit=6`，交替发 12 个请求：**恰好 6 个 200、6 个 429**。Valkey 中可见 `{api_key:<hash>}:requests` 等计数键。

预扣/结算 Lua 原型（`poc/p0/reserve.lua`、`settle.lua`）在 Valkey 7.2 上：

| 用例 | 结果 |
|------|------|
| 余额 1000，1000 个并发预扣各 3 | 成功 333、余 1，不超卖 ✅ |
| 同一 call_id 重复预扣 | 只扣一次 ✅ |
| 预扣 10、结算 4；重复结算 | 退差正确；重复返回 -1 ✅ |
| 余额 0、授信 50 | 第一笔 50 成功，第二笔拒绝 ✅ |
| 串行单次预扣 | p50 0.11 ms，p99 0.24 ms |

### #6 无许可证可用性

无 `LITELLM_LICENSE` 时可用：`/team/new`、`/team/update`、`/key/generate`、`/key/update`、`/key/info`、`/key/block`（被 block 的令牌立即 401）、`/key/unblock`、`/user/new`、`/model/new`（需 `STORE_MODEL_IN_DB=True`）、`/spend/logs`、`/user/daily/activity`。

**不可用**：`/global/spend/report` 返回 400「You must be a LiteLLM Enterprise user to use this feature」。开发技术方案 4.1 / 5.15 与选型方案 6.4 把它列为成本分摊来源，**需更正**：成本分摊只用我方 ClickHouse 数据，`/user/daily/activity` 作为交叉核对。

**SpendLogs 主键**：成功记录的 `request_id` 是**上游响应 id**（如 `chatcmpl-xxx`），不是 `litellm_call_id`；后者在 `metadata` JSON 中。上游若返回重复 id，后续记录会因主键冲突被丢弃（假上游初版即如此）。方案 5.5「hold 到期后按 call_id 查 `/spend/logs` 补结算」须改为按令牌与时间窗口查询后在 metadata 中匹配 call_id，或以我方事件流为准、SpendLogs 仅作对账。

### #7 时延与吞吐

压测：并发 20，非流式，假上游直连基线 645 QPS / p50 25 ms。

| 场景 | QPS | p50 | p99 |
|------|-----|-----|-----|
| LiteLLM 1 worker，无钩子 | 38 | 521 ms | 686 ms |
| LiteLLM 1 worker，探针钩子 | 40 | 496 ms | 676 ms |
| LiteLLM 1 worker，钩子＋Valkey 预扣 | 39 | 503 ms | 663 ms |
| LiteLLM 4 workers，钩子 | 130 | 69 ms | 641 ms |

- **插件（含预扣）对吞吐与时延无可测影响**。钩子内计时在事件循环空闲时 p50 0.1 ms；满载时预扣 await 计到 48 ms，那是事件循环排队，而非 Valkey 耗时（同负载下有无预扣端到端无差别）。
- **LiteLLM 自身单 worker 约 40 QPS**，CPU 未跑满（单进程约 60%），压测客户端与上游同机共享 4 vCPU，绝对值偏低、不代表生产硬件。但按此比例，设计规模峰值 2000 QPS 需要的 worker 数量可观。**性能风险（方案 13.2「Python 数据面性能不足」）由「中」上调为「高」**，P1 必须在生产规格机器上复测并找出单 worker 瓶颈（DB 写入、日志、鉴权缓存等配置项）。

### #9 流式按句截断

在 `async_post_call_streaming_iterator_hook` 中遇到违规句时，改写该块为 `finish_reason=content_filter` 并结束迭代：客户端收到前 2 句、`content_filter` 与 `[DONE]`，违规句未下发 ✅。

但被截断的调用：**没有成功回调、没有失败回调、没有 SpendLogs 记录**，LiteLLM 自身的预算也不会扣减。三种处理方式实测：

| 方式 | 客户端总耗时 | 回调与 usage |
|------|-------------|--------------|
| A. 截断即返回 | 0.73 s | 无回调，无记录 |
| B. 截断后同步读完上游再返回（不下发） | 2.28 s（等上游生成完） | 成功回调，**上游真实 usage** |
| C. 截断后后台读完上游 | 0.73 s | LiteLLM 已关闭上游连接，读到 0 块，无回调 |

### #10 内容安全时延

未测：需要已签约云厂商的内容安全接口账号与网络放行。

## 未完成项与所需支持

| 项 | 需要 |
|----|------|
| #2 真实上游 usage | 开放各模型 API 主机的网络访问，并通过安全表单提供各家 API Key |
| #10 内容安全时延 | 云厂商内容安全接口的网络放行与账号凭证 |
| Valkey 8 复测 | 在派生镜像 CI 或预发环境用 `valkey/valkey:8` 复跑 `bench_reserve.py` |
| 生产规格性能 | P1 在目标机型上复测，定位 LiteLLM 单 worker 瓶颈 |

## 待决策：截断调用如何计费

- **方式 A＋插件自报**：截断即返回，插件在截断时自行发出结算事件，usage 按已下发内容估算（`usage_source=estimated`）。客户端体验最好；上游随连接关闭停止生成，平台实际成本接近估算值。
- **方式 B**：截断后读完上游，拿到真实 usage。计费准确，但客户端要等上游生成完，期间连接占用。

推荐 A：截断是低频事件，估算误差有限，且与断连（#3）的处理口径一致。
