# P0 PoC 报告

| 项 | 内容 |
|----|------|
| 日期 | 2026-12-12 |
| 对应 | 开发技术方案 v1.1 第 13.1 节 PoC 清单 |
| 环境 | LiteLLM 1.113.3（pip 安装，与派生镜像同版本）、PostgreSQL 16、Valkey 7.2.14（apt；ADR-0002 目标为 Valkey 8，待复测）、4 vCPU 沙箱 |
| 上游 | 自写假上游 `poc/p0/fake_upstream.py`：OpenAI 兼容，流式每句 0.2 s，末尾带 usage（含 `cached_tokens`、`reasoning_tokens`）。2026-12-12 补测真实上游：火山方舟 Coding Plan（见文末「真实上游补测」） |
| 代码 | `poc/p0/`：探针钩子、假上游、预扣/结算 Lua 原型、压测脚本；真实上游补测用 `upstream_usage.py`、`real_upstream_cases.py`、`config_ark.yaml` |

## 结论一览

| # | 假设 | 结论 | 对方案的影响 |
|---|------|------|--------------|
| 1 | 钩子抛异常可控制状态码与错误体 | ✅ 成立，须用 `ProxyException` | 5.4 节写明用法 |
| 2 | 回调可取得完整 usage | ✅ 火山方舟 2 个模型成立（缓存、推理 token 完整）；⚠️ 豆包流式**重复下发 usage 块**；其余 7 家**未测**，千帆额度用尽 | 计费只取回调 usage，不累加流式 usage 块 |
| 3 | 断连后回调带已产生 usage | ⚠️ 有回调，但 usage 是 LiteLLM **本地估算**（真实上游复测结论相同） | 结算事件须标注 usage 来源 |
| 4 | 钩子内可读令牌 metadata | ✅ 成立 | 无 |
| 5 | 多副本限流计数一致 | ✅ 成立（2 实例共用 Valkey） | 无 |
| 6 | 所用能力无许可证可用 | ❌ **`/global/spend/report` 是 Enterprise 功能** | 6.4 节更正数据来源 |
| 7 | 插件附加时延 P99 < 3 ms | ✅ 插件对吞吐无可测影响；❗ LiteLLM 本身吞吐偏低 | 性能风险上调，P1 须在生产规格硬件复测 |
| 8 | 预扣 Lua 在 Valkey 上行为正确 | ✅ 成立（7.2） | Valkey 8 复测 |
| 9 | 流式可按句截断 | ⚠️ 能截断，但**截断后的调用对 LiteLLM 完全不可见**；真实上游下**逐块匹配会漏，须按句缓冲后再下发** | 插件须自行产出结算事件（已决策，见文末）；输出侧按句缓冲 |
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

真实上游补测见文末「真实上游补测」：火山方舟两个模型的字段与假上游一致；其余各家仍**未验证**。

### #3 客户端中途断开

客户端 0.7 s 后断开（已收 4 句）：成功回调**会触发**，SpendLogs 有记录，但 usage 为 `prompt=8, completion=28`，是 LiteLLM 按已下发内容本地估算的（上游实际 `prompt=50`），缓存与推理 token 为 0。

**结论**：断连调用的计费基于估算值。结算事件须带 `usage_source: upstream | estimated` 字段，估算类单独进对账报表。真实上游复测结论相同（见文末）。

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

真实上游复测三种方式结论相同，但发现**逐块匹配违规词会漏**，见文末「真实上游补测」。

### #10 内容安全时延

未测：需要已签约云厂商的内容安全接口账号与网络放行。

## 真实上游补测（2026-12-12）

| 项 | 内容 |
|----|------|
| 上游 | 火山方舟 Coding Plan，OpenAI 兼容接口 `https://ark.cn-beijing.volces.com/api/coding/v3`；千帆 Token Plan `https://qianfan.baidubce.com/v2/tokenplan/personal` |
| 模型 | `deepseek-v4-1-flash-261017`、`doubao-seed-2-1-lite-260915` |
| 方式 | 先直连上游记录原始 usage（`upstream_usage.py`），再经 LiteLLM 1.113.3 ＋ 探针钩子复测 #2 #3 #9（`config_ark.yaml`、`real_upstream_cases.py`） |
| 局限 | 两者都是**个人订阅接口**，结论只代表这两个接口，按量计费接口（方舟 `/api/v3`、千帆 `/v2`）的字段可能不同；个人订阅不得用于生产。千帆调用全部返回 429 `credit_quota_exceeded`（Token Plan Person monthly quota limit exceeded），**未能测试** |

### #2 usage 字段

| 场景 | 结果 |
|------|------|
| 非流式，同一长前缀连续两次（deepseek） | 第二次 `prompt_tokens_details.cached_tokens = 1408 / 1486`，前缀缓存生效；`completion_tokens_details.reasoning_tokens` 每次都有 |
| 流式，带 `stream_options.include_usage` | 末尾 usage 块字段齐全 |
| 流式，**不带** `include_usage` | 方舟**仍然**在末尾下发 usage |
| 流式，豆包 `doubao-seed-2-1-lite` | 上游把同一个末尾 usage 块**下发两次**（内容完全相同） |
| 经 LiteLLM | 回调 `standard_logging_object` 中 `prompt/completion/total_tokens` 与缓存、推理 token 均与上游一致；豆包重复的 usage 只计一次，客户端也只收到一次 |
| 推理开关 | 方舟的 `thinking` 参数直接放在请求顶层会被 LiteLLM 以 400 拒绝（`openai/` 模型不认识该参数），须放进 `extra_body` |

**结论**：计费**只取 LiteLLM 回调里的 usage**，不得自行累加流式响应中的 usage 块，否则豆包类模型会重复计费。适配器须处理上游私有参数（如 `thinking`）经 `extra_body` 透传。

### #3 客户端中途断开

流式请求（约 800 字文章）在 4 s 后断开（仍处于推理阶段）：成功回调触发，`prompt_tokens = 29`；同一提示词直连上游得到的真实 `prompt_tokens = 26`。说明回调中的 usage 仍是 LiteLLM 本地估算，结论与假上游一致。与假上游不同的是，这次估算把已下发的推理内容计入了 `reasoning_tokens`。

### #9 流式截断

| 方式 | 客户端 | 回调与 usage |
|------|--------|--------------|
| A. 截断即返回 | 0.9–1.6 s 收到 `content_filter` | 无回调，无记录 |
| B. 截断后读完上游再返回 | 1.1 s（本例输出很短） | 成功回调，上游真实 usage |
| C. 截断后后台读完上游 | 0.9 s | 无回调，无 `bg_drained` 记录 |

三种方式结论与假上游一致，已决策的方式 A＋插件自报不变。但发现两个问题：

1. **逐块匹配会漏**：假上游每块是一整句，真实上游会把一个词拆到多个块里（如 `BAN` ＋ `NED`）。原探针钩子按单块匹配，两次都没拦住，违规词原样下发给客户端。探针已改为匹配累积内容（`probe_hooks.py`）。
2. **累积匹配仍会泄露前缀**：改为累积匹配后能截断，但违规词的第一个字符 `B` 在识别前已经下发。

**结论**：输出侧内容安全必须**按句缓冲**：钩子先缓存当前句，整句送审通过后再下发，不能边收边下发、事后截断。这会给每句增加一次送审延迟，首字时延受第一句送审耗时影响，需结合 #10 实测评估。

## 未完成项与所需支持

| 项 | 需要 |
|----|------|
| #2 真实上游 usage | 火山方舟已补测。其余各家（含千帆，Token Plan 当月额度已用尽）仍需网络放行与 API Key；个人订阅接口（Coding Plan / Token Plan）之外，还应补测按量计费接口 |
| #10 内容安全时延 | 云厂商内容安全接口的网络放行与账号凭证 |
| Valkey 8 复测 | 在派生镜像 CI 或预发环境用 `valkey/valkey:8` 复跑 `bench_reserve.py` |
| 生产规格性能 | P1 在目标机型上复测，定位 LiteLLM 单 worker 瓶颈 |

## 已决策：截断调用如何计费

采用**方式 A＋插件自报**（2026-12-12 确认）：截断即返回，插件在截断时自行发出结算事件，usage 按已下发内容估算，`usage_source=estimated`。理由：截断是低频事件，估算误差有限，客户端无需等待，且与断连（#3）的处理口径一致。

未采用方式 B（截断后读完上游拿真实 usage）：客户端要等上游生成完（实测 2.28 s 对 0.73 s），期间连接占用。
