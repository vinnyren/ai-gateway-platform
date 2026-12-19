# 渠道管理 净室规格

| 项 | 内容 |
|----|------|
| 规格编写人 | 平台架构组 |
| 合规签字 | 待签 |
| 关联实现 | `packages/domain/src/gw_domain/catalog.py`、`apps/portal_api/src/portal_api/channels.py`、`apps/portal_api/src/portal_api/api/channel_routes.py` |

## 1. 功能描述

运营维护**渠道**：平台调用某个上游模型服务的一条具体接入（上游类型＋地址＋凭证＋上游模型），以及它对外服务的模型名、**合规等级**、权重、优先级和启停。门户是渠道的唯一来源，LiteLLM 里的部署是投影（ADR-0002、0007）。渠道的成本价仍在价目表里按渠道名定价（ADR-0008、0010）；价目表发布后，成本价同步到 LiteLLM 部署的成本字段，供部门原生预算计花费（ADR-0009）。

## 2. 参考来源

方案 8.1 把渠道管理列为参考 one-api（MIT＋署名条款）的功能；ADR-0001 规定不移植 one-api 代码。本规格**没有阅读 one-api 或 new-api 的源码**：渠道＝地址＋凭证＋模型＋权重属于通用形态，以下设计只依据我方方案与 LiteLLM（MIT）的公开接口。

| 来源 | URL | 访问日期 | 许可 | 读取范围 |
|------|-----|----------|------|----------|
| LiteLLM 部署管理接口 | `/model/new`、`/model/update`、`/model/delete`、`/model/info`（1.113.3） | 2026-12-15 | MIT | 接口与授权行为（含源码，MIT 允许） |
| LiteLLM 1.113.3 模型路由 | 本地安装包的 `router_api.py`、`integrations/custom_logger.py`、`proxy/rerank_endpoints/endpoints.py`、`types/rerank.py` | 2026-12-19 | MIT | 模型元数据、回调注册、重排请求与用量 |
| 我方价目规格 | `docs/cleanroom/pricing.md` | 2026-12-15 | — | 渠道成本价规则 |

## 3. 观察到的外部行为

LiteLLM 1.113.3（MIT 核心）：

- 同名（`model_name`）的多个部署组成一个模型组，请求先取 `litellm_params.order` 最小的一组，再按 `litellm_params.weight` 加权随机；部署失败进入冷却。
- `model_info.access_groups` 把部署放进访问组；key 或 team 的 `models` 含组名即可调用组内模型。**`models` 为空表示全部模型，包括组内模型**。
- `model_info.id` 由调用方指定，回调里的 `model_id` 即此值。自定义成本价要写在 `litellm_params` 的 `input_cost_per_token` 等字段（写在 `model_info` 里会被丢弃）。
- `/model/update` 是合并语义：省略或传 null 都清不掉已有字段；`/model/new` 遇到已存在的 id 报错；不存在的 id 查询与删除都返回 400。

## 4. 我方设计

### 4.1 数据

渠道 `channel`：

| 字段 | 规则 |
|------|------|
| `name` | 渠道名，`[a-z0-9][a-z0-9-]{1,62}`，唯一，**不可改**。即 LiteLLM 的 `model_info.id`、用量事件的 `channel_id`、价目表 `channels` 的键 |
| `model` | 对外服务的模型名，**不可改**。内部实验渠道必须以 `exp/` 开头，其他等级必须不以它开头（ADR-0018） |
| `model_kind` | 大模型对话 `large_chat`（默认）、小模型对话 `small_chat`、向量 `embedding` 或重排 `rerank`，创建后不可改 |
| `rpm`、`tpm` | 每分钟请求数 1–1000 万和 token 数 1–20 亿，作为 LiteLLM 的部署容量配置 |
| `timeout_seconds`、`max_retries` | 单次上游超时 1–600 秒，SDK 重试次数 0–5。独立于路由器跨部署重试 |
| `context_tokens` | 上下文上限 1–1000 万。按本地分词器估算，未知模型或分词失败时按字符估算 |
| `dimensions` | 固定输出维度 1–65536，仅适用于支持此选项的 OpenAI 或兼容向量模型 |
| `max_documents` | 重排单次文档数上限 1–10000 |
| `compliance_level` | `official` 官方 / `domestic_subscription` 国内订阅 / `internal_experiment` 内部实验，**不可改** |
| `provider` | 上游类型，固定枚举：`openai`、`anthropic`、`gemini`、`vertex_ai`、`bedrock`、`deepseek`、`dashscope`、`volcengine`、`zai`、`moonshot`、`openai_compatible`、`cohere`、`hosted_vllm` |
| `upstream_model` | 上游的模型标识；投影为 `<provider>/<upstream_model>`（`openai_compatible` 投影为 `openai/<upstream_model>`，此时 `base_url` 必填） |
| `base_url` | 可空；必须是 `https://`，内部实验渠道与非生产环境允许 `http://`（集群内服务） |
| 凭证 | 主密钥环 AES-GCM 密文（附加数据绑定渠道 id），与内容留存、实名分开的第三把密钥（`gateway-channel`）。任何接口都不回显，只返回「是否已设置」 |
| `weight` | 1–1000，同优先级内的分流权重 |
| `priority` | 0–100，小者优先；同模型组内高优先级的渠道全部不可用时才落到下一级 |
| `status` | `active` 投影进 LiteLLM / `disabled` 从 LiteLLM 移除，可恢复 / `archived` 永久下线，不可恢复 |
| 投影状态 | `projected_at`、`projection_error`（最近一次投影的结果），由同步任务兜底重试 |

### 4.2 投影

- 部署：`model_name = model`；`litellm_params = {model, api_key, api_base, weight, order=priority+1, 成本字段}`；`model_info = {id=name, access_groups, gw_compliance_level}`。
- access group 按合规等级写死：内部实验 → `["internal-experiment"]`，其余 → `["gw-public"]`。
- 成本字段 = 当前价目表 `channels[name]` 的成本价规则（人民币）换算为元 / token：`input_cost_per_token`、`output_cost_per_token`，有缓存读、缓存写、思考单价时同步写入；分档价与按次费用不进 LiteLLM（LiteLLM 的花费只用于部门硬预算熔断，结算与报表以门户价目表重算为准）。价目表没有这条渠道时不写成本字段。
- 幂等：查 `model_info.id`，不存在则新建；存在则更新，但现状里有而期望里没有 `api_base` 或成本字段时（合并语义清不掉），删除后重建，期间该部署短暂不可用。`disabled`、`archived` 则删除（不存在视为成功）。
- team：客户组织 `models=["gw-public"]`；部门 `["gw-public"]`，开通实验权限的部门加 `"internal-experiment"`。

### 4.3 接口与权限

| 接口 | 权限 |
|------|------|
| `GET /api/v1/channels`、`GET /api/v1/channels/{id}` | platform_admin、operations、finance、auditor |
| `POST /api/v1/channels` | platform_admin、operations；内部实验渠道仅 platform_admin |
| `PATCH /api/v1/channels/{id}`（`upstream_model`、`base_url`、`weight`、`priority`、`status` 和七项调用限制） | 同上 |
| `PUT /api/v1/channels/{id}/secret` | 同上 |
| `GET /api/v1/channels/{id}/health` | 同读 |
| `PUT /api/v1/departments/{id}/experiment-access` | platform_admin |

每次增改都写审计（快照不含凭证，只含「凭证已设置 / 已轮换」）。写库提交后立即投影；投影失败不回滚，记 `projection_error`，由 `project-channels` 任务重试。价目表发布后重投影全部启用渠道（成本价同步）。

### 4.4 健康

`health` 查询 ClickHouse 的计量事件。默认统计过去 15 分钟，失败率达到 20% 且计量次数达到 10 次时返回 `degraded`，无记录返回 `idle`，其他情况返回 `healthy`。平台管理员可在「集成管理」修改窗口、最小计量次数和失败率。当前样本不足也可能返回 `healthy`，无计量失败不在分母中。运营须同时检查调用数、失败数和网关监控，详见[复审建议](../verification/unified-review.md)。门户不据此自动摘除渠道。

### 4.5 令牌白名单

- 客户组织令牌：`models` 不得含 `exp/` 模型（422）。
- 部门令牌：`models` 含 `exp/` 模型时，部门须已开通实验权限（422）。

### 4.6 请求协议与计费

运营在「渠道」选模型类型，再填供应商、上游模型标识及限制。配置支持的协议如下。对外模型名就是调用时的 `model`，同名未归档渠道须采用相同类型与向量维度，数据库事务按模型名串行检查。渠道列表的「调用示例」只生成命令，手动执行会产生实际请求。健康检查只查历史用量。

| 类型 | 接口 | 输入和限制 |
| --- | --- | --- |
| 大、小模型对话 | `POST /v1/chat/completions` | `messages` 与显式输出上限共同计入预估上下文。模型规模由运营标注 |
| 向量 | `POST /v1/embeddings` | `input` 为非空文本或文本数组，按每条文本校验上下文。固定维度时自动补充 `dimensions` 并拒绝冲突值 |
| 重排 | `POST /v1/rerank` | `query` 和 `documents` 非空文本数组，按查询与每篇文档的组合校验上下文。`top_n` 可选，范围 1 到文档数 |

重排供应商支持 Cohere、托管 vLLM、DashScope 和 Vertex AI。vLLM 必须填写 Base URL，例如 `https://models.example.invalid`，LiteLLM 会追加 `/rerank`。向量供应商支持 OpenAI、OpenAI 兼容、Gemini、Vertex AI、Bedrock、DashScope 和 Cohere。云厂商仍需按实际服务配置凭据与区域。网关通过 CustomLogger 注册 `/rank` 和 `/v1/rank` 别名，鉴权前规范到原生 `/rerank` 和 `/v1/rerank`，复用 LiteLLM 的请求处理函数。原生 `/v2/rerank` 也可用。

请求示例（均需携带有权调用该模型的令牌）如下。

```json
{"model":"embed-zh","input":["计费规则","申请令牌"],"dimensions":1024}
```

```json
{"model":"rank-zh","query":"如何购买套餐","documents":["在套餐页下单","在令牌页调整限额"],"top_n":1}
```

- 调用限制均可选。PATCH 省略时保留，显式传 null 清除。超时与重试映射为 `litellm_params.timeout` 与 `max_retries`。容量直接映射为 `rpm` 与 `tpm`，启用 LiteLLM 路由前检查，实际限流能力受策略与部署拓扑影响。上线前按目标并发压测并核实各副本合计吞吐量。
- 网关从当前进程的模型注册表读取 `mode`、`gw_model_kind`、`gw_context_tokens`、`gw_dimensions` 和 `gw_max_documents`。同名渠道的上下文与文档数取在用配置最小值。未配置时以服务商限制为准。模型广场优先展示启用渠道的协议和参数。清除非空投影字段时删除重建，期间该渠道短暂不可用。
- 输入审核包含查询与全部文档。向量和重排按输入 UTF-8 字节数预扣，加价目表的按次费，无对话输出预扣。回调按上游实际报告的 token 数及按次费结算。只报告搜索次数的上游请配置按次费，成功无 token 时按一次请求计费，失败无用量时释放预扣。按次价格不进入 LiteLLM 原生部门硬预算。
- 迁移 `0028` 将原有单独标注向量能力（不含对话）的模型归为向量，其余默认大模型对话。上线前核对旧渠道类型，特别是未维护能力的向量渠道。若要更换类型，请先新建独立别名验证，切换流量后归档旧渠道。升级 API、网关与 worker 后执行 `project-channels`，检查渠道同步状态。存在新增供应商记录时，降级会拒绝类型转换并回滚。
- 离线测试见 `packages/gateway_ext/tests/test_model_routing.py`。通过内存 HTTP 传输验证 LiteLLM 的 vLLM 重排和 OpenAI 向量转发及用量回调，另行验证别名鉴权路径。生产验收还需验证完整代理镜像、真实供应商和跨副本限流。

## 5. 与参考的差异

未参考 one-api / new-api，不适用。与 LiteLLM 原生用法的差异：合规等级、access group 与模型名前缀是我方加的硬规则（ADR-0018），LiteLLM 本身不区分。
