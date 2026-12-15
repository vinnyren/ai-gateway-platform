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
| `compliance_level` | `official` 官方 / `domestic_subscription` 国内订阅 / `internal_experiment` 内部实验，**不可改** |
| `provider` | 上游类型，固定枚举：`openai`、`anthropic`、`gemini`、`vertex_ai`、`bedrock`、`deepseek`、`dashscope`、`volcengine`、`zai`、`moonshot`、`openai_compatible` |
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
| `PATCH /api/v1/channels/{id}`（`upstream_model`、`base_url`、`weight`、`priority`、`status`） | 同上 |
| `PUT /api/v1/channels/{id}/secret` | 同上 |
| `GET /api/v1/channels/{id}/health` | 同读 |
| `PUT /api/v1/departments/{id}/experiment-access` | platform_admin |

每次增改都写审计（快照不含凭证，只含「凭证已设置 / 已轮换」）。写库提交后立即投影；投影失败不回滚，记 `projection_error`，由 `project-channels` 任务重试。价目表发布后重投影全部启用渠道（成本价同步）。

### 4.4 健康

`health` 从 ClickHouse 用量明细现算最近 15 分钟该渠道的调用数、失败数与失败率：无调用为 `idle`，失败率 ≥ 20% 且调用数 ≥ 10 为 `degraded`，否则 `healthy`。只读、只供运营判断；自动摘除由 LiteLLM 冷却负责，不由门户改部署。

### 4.5 令牌白名单

- 客户组织令牌：`models` 不得含 `exp/` 模型（422）。
- 部门令牌：`models` 含 `exp/` 模型时，部门须已开通实验权限（422）。

## 5. 与参考的差异

未参考 one-api / new-api，不适用。与 LiteLLM 原生用法的差异：合规等级、access group 与模型名前缀是我方加的硬规则（ADR-0018），LiteLLM 本身不区分。
