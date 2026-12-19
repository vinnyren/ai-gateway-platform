# Gateway、Lens 与下游客户管理验收

2026-12-20 · 分支 `codex/unified-management` · 改造前版本 `45ca3ed` · 实测代理 LiteLLM 1.113.3

## 体验入口

打开[本地体验指南](http://localhost:8890/demo)，选择员工登录，再选择 `admin`，无需密码。演示环境的代理、交易、客户和评测用例都是本地样本，重启后重建。员工与客户使用同一套工作台。客户身份无法通过构造链接取得员工权限。白牌关闭内控后不提供组织洞察、部门令牌或项目服务账号签发。

| 后台页面 | 可以尝试的操作 | 桌面和手机截图 |
| --- | --- | --- |
| [Gateway 管理](http://localhost:8890/admin/gateway) | 对 `gw_safety` 试检“演示敏感词”，打开策略组、MCP 服务、工具集、A2A 和认证透传 | [桌面](screens/litellm-gateway.png) · [手机](screens/litellm-gateway-mobile.png) |
| [路由与容错](http://localhost:8890/admin/routing) | 选择路由策略，配置重试、降级、缓存、预算和限流，核对发布版本 | [桌面](screens/litellm-routing.png) · [手机](screens/litellm-routing-mobile.png) |
| [虚拟密钥策略](http://localhost:8890/admin/key-policies) | 按别名或标签检索，读取网关值，给项目签发服务令牌，调整策略或吊销 | [桌面](screens/litellm-key-policies.png) · [手机](screens/litellm-key-policies-mobile.png) |
| [下游客户](http://localhost:8890/admin/downstream) | 进入 `starlink` 客户的用量，查询 `demo-starlink`，查看团队和成员预算 | [桌面](screens/litellm-downstream.png) · [手机](screens/litellm-downstream-mobile.png) |
| [Lens 开发者](http://localhost:8890/admin/lens) | 展开步骤时间线、检查调查证据，在提示词与评测中比较“客服分流”的两个版本 | [桌面](screens/litellm-lens.png) · [手机](screens/litellm-lens-mobile.png) |
| [Lens 组织洞察](http://localhost:8890/admin/lens-insights) | 按部门、成员、工作类型和项目查看成本，下载重复流程的技能草案，从信号创建待审核护栏 | [桌面](screens/litellm-lens-insights.png) · [手机](screens/litellm-lens-insights-mobile.png) |

## 对标范围与结果

基线采用用户提供的《LiteLLM 开源版功能深度调研报告》20261219 版第 2 至 5 节、固定版本代理运行结果与官方文档。以功能核对。沿用 Vue 3、FastAPI、现有账务、权限和审计体系。原生管理由服务端专用接口调用，Lens 由本平台实现。没有复制企业版源代码或引入第二套后台登录。

| 领域 | 工作台支持 | 已核对的边界 |
| --- | --- | --- |
| [网关接口](https://docs.litellm.ai/docs/simple_proxy) | 从当前代理 OpenAPI 提取分组、路径、方法与字段名，可筛选、翻页。渠道页管理大模型、小模型、向量和重排渠道、连接、试跑、投影与回退 | 真实代理提供 811 条路径、1,107 个操作。目录只读，演示目录为 22 项样本。批处理、文件、微调、音视频等原生操作没有逐项实现管理表单和调用测试 |
| 流量调度 | 六种内置策略、路由分组、优先级、亲和、加权切换、三类降级、异常和模型重试、超时、冷却、预检、部署限流、全局并发、动态借用与均分、提供商日预算、历史恢复 | 真实代理验证发布、回读与恢复。提供商预算运行值从 120 改至 77，动态限流阈值 82%，占满并发槽后 429，释放后 200。未验证大规模多副本分配公平性和真实供应商超额切换 |
| [缓存](../deploy/routing.md) | 本地、Redis 协议、S3、GCS、Redis Semantic、Valkey Semantic、Qdrant Semantic。按受信清单开放，记录计划、相似度、有效期及版本 | Redis 和本机 S3 兼容存储实测两枚令牌分别首次未命中、再次命中。五种高级后端测试了配置、作用域、窗口与页面切换。GCS 与三种语义库未连接真实外部服务 |
| [Virtual Keys](https://docs.litellm.ai/docs/proxy/virtual_keys) | 员工、客户、项目服务账号，模型白名单、来源网段、RPM、TPM、并发、日预算、临时增额、标签、别名、暂停和吊销。服务密钥仅签发时展示 | 实测 OSS 原生标签返回 403，原生临时增额未持久化。平台通过令牌元数据与日上限实现。增额过期后拒绝继续推理，周期对账恢复原日额度，失败会保留待核对状态。标签用于平台筛选，不等同于原生付费标签计费 |
| [护栏](https://docs.litellm.ai/docs/proxy/guardrails/quick_start) | 调用前、调用后、并行、仅记录，流式范围、默认开关、跳过系统与工具消息，关键词、Presidio、外部服务和模型评审，策略组、试检和七日指标 | 四种配置在真实代理完成登记、回读、删除。关键词实测拦截。策略组发布即定版，改动用新名称迁移。未验证外部 PII 服务、真实评审推理、独立护栏负载均衡和商业护栏集成 |
| [MCP](https://docs.litellm.ai/docs/mcp/) 与智能体 | 受信地址、协议、访问组、工具白名单、并发、限流、工具集、服务健康、工具发现、智能体开关与用量，固定路径认证透传 | 原生增改删均回读校验。工具集只能引用已授权工具，撤下前核对引用。未用外部 OAuth 身份执行工具、运行第三方 Agent 或验收真实调用账单 |
| [Customer Management](https://docs.litellm.ai/docs/proxy/customers) | 单应用令牌、组织边界、三层自动登记及维护、成员模板、独立预算与临时覆盖、提额和审批、分日用量、逐笔费用、签名通知、旧版终端用户 | 真实代理验证拒绝、授权、三层归集、预算拦截、模板和审批。单笔请求按归属再次过滤。签名与重试使用 HTTP 替身。容量沿用代理上限，默认严格登记。旧版与新体系不自动合账。应用目录、应用组和自定义毛利规则没有完整管理界面 |
| [Lens 开发者](https://docs.litellm.ai/docs/proxy/lens) | OTLP JSON 与 Protobuf、网关尝试链、步骤与信号、证据回查、定时调查、模板版本与回滚、数据集、双版本质量、费用与延迟、PR 门禁 | ClickHouse 保存 14 天追踪元数据。只保存角色序列和工具名称等白名单字段，调查不能执行任意 Python。评审器对规则候选排序，调查按原始步骤复核。离线评测与门禁接口已测，在线模型使用 HTTP 替身，未运行远程 GitHub Actions |
| Lens 组织洞察 | 组织到部门、成员、项目和渠道下钻。按渠道模型类型拆分工作，展示 Token、成本、缺报和失败。按重复工具顺序生成可复核的 `SKILL.md`，信号关联评审护栏 | 同模型跨渠道按已知均价试算，仅选择成功且成本完整的对话分组。未校正质量、供给和输入输出结构。工作类型未做语义分类。技能是供人工审核的步骤草案 |
| 运营与认证 | 沿用 OIDC、员工和客户身份域、角色授权、模型用量观测、运行中心、审计日志、Prometheus 和现有日志集成。新增队列、健康、护栏与智能体观测 | 没有将每个第三方回调、完整 Prometheus 指标和上游商业功能做成单独可写页面。当前范围无法声明与全部上游产品等价 |

## 部署与运行

1. 保留数据库备份，用新版本部署门户、worker 与网关扩展。PostgreSQL 连续升级 `0032`、`0033`、`0034`。ClickHouse 执行 `python -m portal_worker migrate-clickhouse`，确认 `0017_lens_span` 在各副本生效。降级前需处理令牌策略与 Lens 记录。已有生产数据库未修改。
2. 用 `python -m gateway_ext.launch` 单进程启动网关，按副本扩展。配置 `PORTAL_GATEWAY_VALKEY_URL` 与 `GATEWAY_VALKEY_URL` 指向同一持久化库。保留网关审计、用量和鉴权回调。令牌增额到期由 `python -m portal_api.maintenance reconcile` 恢复，Helm 默认每五分钟执行。任务不可用时，过期增额不会继续放行推理。
3. `PORTAL_GATEWAY_TARGETS` 或 Helm `gatewayTargets` 登记受信 HTTPS 地址，按 `mcp.`、`agent.`、`guard.`、`pass.` 分组。示例为 `{"mcp.search":"https://tools.example.org/mcp"}`。界面仅能选择标识。代理密钥由部署端注入。外部登记的资源只读。网关回读不一致时先核对再重发。
4. [路由与缓存说明](../deploy/routing.md)包含 `GATEWAY_CACHE_PROFILES` 格式。Helm `litellm.dynamicRateLimiter=true` 启动动态回调，需要滚动重启。受控发布不会替换基础设施凭据。
5. [客户接入说明](../downstream-customers.md)涵盖身份头、严格模式、Webhook 密钥及容量。默认不启用外部投递。对账前确认成本单位，平台以元计价，原生端点可能有自己的计价单位。
6. [Lens 接入说明](../ops/lens-developer.md)涵盖采集、调查、在线预算与 CI。Compose 提供 `lens-worker`，Helm 的 `lens.schedule` 默认每五分钟运行到期调查。在线模型默认关闭。启用时配置 `lens.gatewayUrl`、`lens.models`、`lens.keySecretName`，用独立限额虚拟密钥，默认每日最多 100 次调用。`PORTAL_LENS_GATEWAY_URL` 要求 HTTPS。
7. 菜单和 API 同时鉴权。资源读取需全局 `integration:read`，变更另需 `integration:manage`。项目签发还需所在部门 `token:manage`。Lens 与单笔查询需 `observability:read`，组织实名还需全局成本报表权限。缺少实名权限时显示摘要。管理密钥不进入浏览器。

## 本次验收证据

- [业务按钮清单](lens-buttons.md)覆盖 292 / 292 个模板位置。[门户 API 与浏览器矩阵](lens-api.md)记录 224 / 224 个操作的成功响应。Chrome 全站 54 条、白牌 1 条、补充复测 3 条，合计 58 次流程执行和 1,473 次点击。补测包含后增的单笔费用按钮、护栏策略组、令牌和 Lens 联动。每个模板位置的点击无法代表所有条件、输入值、租户、角色与第三方服务组合。
- 页面测试使用真实门户、PG、Valkey、ClickHouse 和隔离的代理替身。最终演示站逐页验证 1440 × 940 与 390 × 844，六页均无文档横向溢出。生产构建未带点击探针。
- 真实代理独立验证使用 [Gateway 契约](../../tools/e2e/gateway_contract.py)、[下游客户契约](../../tools/e2e/downstream_contract.py) 和 [固定版本管理测试](../../packages/contracts/tests/test_litellm_admin_contract.py)。运行时使用本机一次性代理、空测试库和 `mock-chat`。只向本机开放测试端口。设置 `LITELLM_CONTRACT_URL` 与 `LITELLM_CONTRACT_KEY`，下游客户测试还需 `LITELLM_CUSTOMER_CONTRACT_VALKEY_URL`。脚本有写入操作，结束后丢弃隔离库。
- 真实上游推理、外部通知、真实交易和生产集群均未参与本轮验证。原始 Playwright 跟踪可能包含会话和临时令牌，仓库只保存汇总结果和无凭据的截图。


### 复核结果

| 检查 | 结果 |
| --- | --- |
| 后端与网关扩展 | 主套件 757 项通过，另跑高可用 4 项和原生管理契约 2 项，共 763 项通过。22 条第三方依赖警告，涉及 Pydantic 类型提示和 OpenTelemetry 旧日志接口 |
| 前端 | Vitest 12 个文件共 26 项通过。Vue 类型检查和生产构建通过，Vite 提示部分压缩分块超过 500 kB |
| 静态与部署 | Ruff、格式检查、mypy 365 个文件、4 条模块依赖约束、锁文件、OpenAPI 一致性、Compose 配置通过。Helm 7 组 lint 和渲染覆盖外部依赖、内置 Valkey、哨兵、白牌、压测、动态限流与在线 Lens 参数。未部署 Kubernetes |
| 演示回访 | 实际登录 `8890`，校验[单笔费用](screens/litellm-charge.png) 800 Token，关键词试检显示已拦截，调查信号能打开对应步骤时间线。演示环境的测试数据初始化端点返回 404 |

### 代理侧观察记录

| 场景 | 结果 |
| --- | --- |
| 入口鉴权 | 未绑定应用与跨组织调用均返回 403，授权调用返回 200。组织、团队和成员均能查询到同一成功调用。成员硬预算为零时返回 429 |
| 费用明细 | 依据代理真实 SpendLogs 的同一条请求记录，分别按组织、团队和成员检索，各返回一条。改用无关 ID 返回空 |
| 原生资源 | 关键词、Presidio、外部护栏、模型评审和策略组均完成注册、回读和撤下。MCP、工具集、A2A 与透传还完成修改。关键词修改后确认实际拦截。更新模型评审时按满分 100 设置权重 |
| 缓存 | 本机 SeaweedFS 独立桶，使用 LiteLLM 的 S3 实现。发布后核对运行类型、命名空间和隔离状态。两枚令牌发送相同问题，两轮均为首次缺少命中头、二次带命中头且复用各自响应 ID。不同令牌的响应 ID 不同。结束后关闭缓存 |
| 项目服务令牌 | 以专用签发端点创建。过期增额元数据返回 429，恢复原预算返回 200。暂停状态、别名、标签、RPM 和日上限回读一致。另用真实 PostgreSQL 验证回收失败后的重试和重复执行 |
