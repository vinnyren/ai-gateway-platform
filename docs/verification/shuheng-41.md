# 枢衡 v1.9 余下 41 项核对与实机验收

> 本页保留当次结果。余下 7 项沙箱、10 项隔离实验与 2 项基础设施的后续结果见[19 项本机验收](shuheng-19.md)。

2026-12-20 · 本地分支 `codex/shuheng-v19` · 基线 `1c5910b` · 实现 `a5e7518`

[统一管理后台](http://localhost:8890/admin) · [账号与操作说明](http://localhost:8890/demo) · [按钮清单](shuheng-41-buttons.md) · [API 清单](shuheng-41-api.md) · [计量与追踪](shuheng-41/metering.json) · [测试记录](shuheng-41/verification.json)

## 本机可体验范围

按[上轮清单](shuheng-review-matrix.md)原分类逐项对齐，先核对 21 项联测，再核对 8 项原沙箱、2 项外验和 10 项隔离实验。Playground 已从原沙箱项转为实机验证。支付、短信和邮件未向真实商户、号码或收件人发送。多活和伸缩只有单机或受控环境验证。个人账号池和出口代理十项遵循隔离要求。下表标注了每项的实际范围，不能作为全平台生产验收签字。

### 验证结果

| 范围 | 实测 | 说明 |
|---|---|---|
| 全量后端 | 1,034 项通过，0 失败，0 跳过 | 高可用 19 项用时 4.97 秒，其余 1,015 项用时 187.36 秒。不含服务准备时间，另有 23 条依赖警告。 |
| 前端与静态检查 | 44 项单测、类型检查、构建、Ruff、依赖边界通过 | 发布构建有大于 500 kB 的分块提醒。 |
| 浏览器 | 110 个场景通过，2,478 次点击 | 164 项说明可见并可直达。606 处业务按钮中，常规触发 585 处，空库与实机另触发 21 处。 |
| 门户 API | 371 项均观察到成功响应 | 常规跟踪 370 项。另在实机保存内部路由原值并回读。 |
| 独立实机 | 两种推理协议、模型上下架、计量、Lens、四个个人模型 | 常规回归仍有夹具。控件触发与成功响应不能证明每种输入、权限或供应商组合。 |

### 操作路径

1. [渠道](http://localhost:8890/admin/channels)用员工 `admin` 登录。新建时可选已核验的自托管地址，填写自己的渠道名、对外模型名和上游名。演示已配置 `workstation-local` 和 `local-inference`。先创建渠道，再按下一步配置计价。
2. 在[价目表](http://localhost:8890/admin/price-books)提交售价与采购成本，用 `finance` 在审批中心复核。此步须在计价试跑前完成。实测从空库首版走通，在旧库新建第 4 版，逐字段比较保留第 3 版原有规则。自托管测试设为人民币每百万 Token 输入 2 元、输出 8 元，采购成本输入 1 元、输出 4 元。费用单位为微元，按本地沙箱余额账结算。
3. 返回渠道，在模型发布中录入供应商凭证、创建配额池、分配绑定、回读、试跑。候选版本默认使用当前上游，变更候选才显示测试组。渠道预案可同步实时并发与排队。
4. 运营 `ops` 在[模型上架](http://localhost:8890/admin/catalog)填写展示资料、授权依据和受众，选择仅已登录客户，检查后交 `admin2` 复核。已核验自托管权重只允许本地受限发布，不授予公开销售资格。已绑定渠道在渠道页的路由设置中调权，实测权重 3、优先级 0，回读 LiteLLM 的 order 为 1。测试组和灰度阶段禁止直接改权。全局策略在[路由](http://localhost:8890/admin/routing)维护。
5. 在另一浏览器会话从客户入口以 `demo` 登录，在[令牌管理](http://localhost:8890/admin/my/tokens)签发新令牌并保管好仅显示一次的值。到[概览](http://localhost:8890/admin/my/overview?topic=POR-03)打开 Playground，选择 `local-inference`，输入问题，填写令牌并确认调用。测试令牌已吊销。旧替身签发的令牌无法迁移明文，需重签。
6. 从[客户调用明细](http://localhost:8890/admin/my/usage)核账。员工从[用量与计费](http://localhost:8890/admin/insights)按模型筛选，在 [Lens](http://localhost:8890/admin/lens)查看请求与尝试。员工个人套餐走原有内部角色、所有者、部门和模型范围检查，个人编程请求需要专有授权。后台密钥和个人令牌不会随报告分发。

[部署回读截图](shuheng-41/gateway.png) · [商品资料](shuheng-41/catalog.png) · [真实容量](shuheng-41/capacity.png) · [客户用量](shuheng-41/usage.png)

### 重点缺陷与复测

- 持久演示不再初始化管理替身、模拟网关、业务种子或模拟部署快照。普通渠道接入真实 LiteLLM 管理、推理、鉴权和结算。旧库 6 个保留域名渠道由界面停用，保留历史数据。真实代理不可达时管理操作报错，推理返回不可用。隔离回归环境仍使用可控夹具。
- 隔离复现未上架模型已能直接调用。修复后客户发现接口和推理预扣都使用同一发布快照，叠加 LiteLLM 自身授权。审批前不可见、直接请求 404，复核后可见且两种协议都返回 200，下架后再次不可见且 404。按组织灰度，缺少快照时暂停客户新请求。同步周期为本地 1 秒，默认 15 秒，快照 60 秒过期。发布和下架为异步生效。未复核的旧目录条目须重新发布。升级时先更新 worker 并验证快照，再切代理。
- Messages 转 Chat 的嵌套回调曾被记为流中断和第二次尝试。已按同一部署、特定回调顺序和请求上下文合并，保留跨渠道和真实重试。旧记录维持原始状态。最终两次模型调用逐行比对 PostgreSQL、账本交易关联、ClickHouse 用量和请求链，均只有 1 次成功尝试。
- [OpenAI 流式请求](http://localhost:8890/admin/lens?trace=e5bae4268d76b35bea1a0ef53e57999f)输入 40、输出 2，售价 96 微元、成本 48 微元。[Messages](http://localhost:8890/admin/lens?trace=35abf89aab4504adc0adcad997b39c97)输入 35、输出 2，售价 86 微元、成本 43 微元。输入合计包含缓存读取。网关追踪另可从请求列表按请求号查看。
- 后台通过受控 OpenCode 路径实际调用了火山 DeepSeek V4.1 Flash 1214、GLM 5.3 和千帆 ERNIE 5.5 Flash Preview、ERNIE Light DT 1.0。增加一次渠道试调和两个模型的发送按钮回归。本轮共新增 7 条计量记录，累计 24 条、48 次链路查看。成本由本地冻结版本估算合计 8,903 微元，未向客户扣费。DeepSeek 只请求 1214。历史数据及本次回执合计见[计量文件](shuheng-41/metering.json)。
- 前端默认版本变化后，灰度组输入框只有更换版本才出现，点击回归改为验证默认值后再更换。价目表测试限定在新建的价格行内。金额测试先核对整数微元，再核对界面格式，允许省略无意义尾零。
- 全量运行分两段，先运行用到多副本和 Sentinel 的两个文件，销毁该专用集群后运行其余文件。两段互斥，缺少依赖或跳过测试都会失败。限制副本后台调度并隔离测试存储，检查拒写专用 Valkey 配置。选主时只允许原始发现暂时不可用，所有业务写入均须成功，仍限 30 秒，切换后须读回最后一个值。保留已发现的超时与失败原因，详见测试记录。

## 21 项联测

| 编号 | 入口与账号 | 本次范围 | 核对与结果 | 仍需注意 | 代码与测试 |
|---|---|---|---|---|---|
| P0 GW-01 | [OpenAI 兼容接口](http://localhost:8890/admin/gateway?topic=GW-01) · `admin` | 实机 | 客户从后台签发虚拟令牌，在 Playground 流式调用，另用 SDK 计时客户端发起非流式调用。已验证个人模型不可访问，未发布和已下架模型不可发现、不可推理。 | 聊天与发现通过。图像、音频和全部供应商兼容性需按各自服务验收。 | [catalog_routes.py](../../apps/portal_api/src/portal_api/api/catalog_routes.py) · [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| P0 GW-02 | [Anthropic 兼容接口](http://localhost:8890/admin/gateway?topic=GW-02) · `admin` | 实机 | 用同一客户令牌请求 /v1/messages，回读实际用量。协议转换与原生重试分开计数。 | 验证了 Messages 转 Chat，未接入原生 Anthropic 商户。 | [launch.py](../../packages/gateway_ext/src/gateway_ext/launch.py) · [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| P0 CH-05 | [上游凭证管理](http://localhost:8890/admin/channels?topic=CH-05) · `admin` | 实机 | 后台登记真实上游密钥，确认响应未回显原文。另在隔离库轮换共享连接至 v2，核对读取版本。 | 真实供应商密钥未做破坏性轮换。部署主密钥由服务管理员保管。 | [release_routes.py](../../apps/portal_api/src/portal_api/api/release_routes.py) · [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) · [空库建档](../../apps/portal_web/e2e/personal-onboard.mjs) |
| P0 CH-06 | [渠道测试台](http://localhost:8890/admin/channels?topic=CH-06) · `admin` | 实机 | 候选上游版本默认回填，真实工具试跑返回用量与文件指纹。验证了失败、回读漂移、回退和跨角色复核。 | 自托管权重仅供已登录客户演示，不替代正式基线与合同授权。 | [__init__.py](../../apps/portal_api/src/portal_api/personal/__init__.py) · [plan-receipts](../../apps/portal_web/e2e/plan-receipts.e2e.ts) · [个人实机](../../apps/portal_web/e2e/personal-lab.mjs) |
| P0 IAM-02 | [认证中心](http://localhost:8890/admin/system/accounts?topic=IAM-02) · `admin` | 独立联调 | 两套本机 Keycloak 分别完成主域、恢复域认证，LDAP 首次绑定、多因素认证和无权限账号拒绝均通过。 | 8890 保留本机身份选择器，不对公网开放。企业 SAML 未接入。 | [auth.py](../../apps/portal_api/src/portal_api/auth.py) · [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| P0 IAM-07 | [实名与目录同步](http://localhost:8890/admin/employees?topic=IAM-07) · `admin` | 独立联调 | SCIM HTTPS 预览冲突、建档、离职、撤销会话和令牌均回读，使用合成人员记录。 | 企业权威目录和法定实名源待验。 | [org_routes.py](../../apps/portal_api/src/portal_api/api/org_routes.py) · [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) |
| P0 SEC-04 | [内容审核联动](http://localhost:8890/admin/moderation?topic=SEC-04) · `admin` | 独立联调 | 使用回环审核服务实测中文输入、输出阻断、申诉与复核。服务异常和超时走策略测试。 | 未配置生产审核服务，不对流量覆盖率作保证。 | [moderation.py](../../packages/gateway_ext/src/gateway_ext/moderation.py) · [services](../../apps/portal_web/e2e/services.e2e.ts) |
| P0 OPS-02 | [告警中心](http://localhost:8890/admin/runtime?topic=OPS-02) · `admin` | 独立联调 | 值班安排、主备升级、失败受控重试和恢复关闭，对照本地邮件、短信及签名回调测试接收端。 | 未向真实值班人发送消息。 | [alerts.py](../../apps/portal_api/src/portal_api/alerts.py) · [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| P1 GW-12 | [结构化输出与工具调用一致性](http://localhost:8890/admin/gateway?topic=GW-12) · `admin` | 实机与契约 | 本机模型通过工具名称与参数核验。浏览器和协议用例另行验证了结构化输出预检。 | 不把单个工具成功视为所有 JSON Schema 和供应商均通过。 | [model_trial.py](../../apps/portal_api/src/portal_api/model_trial.py) · [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| P1 CH-09 | [自托管渠道纳管](http://localhost:8890/admin/channels?topic=CH-09) · `admin` | 实机 | 核验本机权重 SHA-256，渠道预案同步 llama.cpp 的运行与排队指标。缺测保持未知，持久环境拒绝手填采集样本。 | 仅接入当前部署的权重，其他服务走已复核采集地址。 | [supplier_routes.py](../../apps/portal_api/src/portal_api/api/supplier_routes.py) · [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| P1 CH-10 | [上游余额/配额同步](http://localhost:8890/admin/channels?topic=CH-10) · `admin` | 独立联调 | TLS 采集器测试、额度工单、耗尽降速和恢复回读通过。上游未报余额时展示未上报。 | 未获取火山、千帆的商用账户余额。 | [supplier.py](../../apps/portal_api/src/portal_api/supplier.py) · [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| P1 CH-11 | [上游价格同步](http://localhost:8890/admin/channels?topic=CH-11) · `admin` | 独立联调 | 核对采集报价与人工确认、异人审批。实机第 4 版增加自托管模型与采购价，保留前版价格和汇率。 | 本机演示单价由本次验收设定。未请求厂商官方报价源。 | [supplier.py](../../apps/portal_api/src/portal_api/supplier.py) · [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| P1 IAM-09 | [会话与设备管理](http://localhost:8890/admin/system/accounts?topic=IAM-09) · `admin` | 独立联调 | 两浏览器会话检查信任、撤销和远程下线，Keycloak 强制注销后原会话失效。 | 企业统一退出需实际身份源支持。 | [sessions.py](../../apps/portal_api/src/portal_api/sessions.py) · [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| P1 IAM-10 | [JWT 认证与 break-glass](http://localhost:8890/admin/system/accounts?topic=IAM-10) · `admin` | 独立联调 | 主域阻断，独立恢复域双人 MFA，拒绝自行审批、限定申请会话、主动终止与退出撤权。 | 没有改动真实企业应急账号。 | [auth.py](../../apps/portal_api/src/portal_api/auth.py) · [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| P1 BIL-12 | [账单订阅与预算预测](http://localhost:8890/admin/my/billing?topic=BIL-12) · `demo` | 独立联调 | 客户月账单订阅、预测、近七日导出和账单通知回执通过。 | 预测为样本推算，未向客户投递。 | [notifications.py](../../apps/portal_api/src/portal_api/notifications.py) · [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| P1 SEC-05 | [注入与 DLP](http://localhost:8890/admin/moderation?topic=SEC-05) · `admin` | 独立联调 | 检测输入和输出敏感内容、流式阻断与误报申诉，真实代理 CRUD 测试回读护栏并确认关键词命中。 | 规则样本有限，生产数据集与外部 DLP 待验。 | [gateway_resources.py](../../apps/portal_api/src/portal_api/gateway_resources.py) · [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) |
| P1 OBS-04 | [OTel 追踪](http://localhost:8890/admin/lens?topic=OBS-04) · `admin` | 实机 | 用 OpenTelemetry SDK 包裹真实推理，经 OTLP HTTP 导入 Lens。核对跨度、模型及输入输出，浏览器打开对应时间线。 | 目标为本机 Lens，未接入企业外部采集集群。 | [lens_traces.py](../../apps/portal_api/src/portal_api/lens_traces.py) · [lens](../../apps/portal_web/e2e/lens.e2e.ts) |
| P1 POR-06 | [消息中心](http://localhost:8890/admin/my/notifications?topic=POR-06) · `demo` | 独立联调 | 分级提醒、风险扫描去重、邮件和短信重试、已读统计及回执展示。 | 站外渠道仅本机接收。 | [notifications.py](../../apps/portal_api/src/portal_api/notifications.py) · [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| P1 VER-02 | [准入测试流水线](http://localhost:8890/admin/runtime?topic=VER-02) · `admin` | 独立联调 | 正式与演练采集路径分别测试。核对独立授权基线、试跑门禁、题目变更和复核人分离。 | 未对四个个人套餐执行全题库调用，不给出厂商真实性结论。 | [collector.py](../../apps/portal_api/src/portal_api/probes/collector.py) · [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| P1 VER-03 | [持续抽检调度](http://localhost:8890/admin/runtime?topic=VER-03) · `admin` | 独立联调 | 周、日及事件任务、去重、失败工单和恢复流程通过调度及界面测试。 | 未跨自然周持续运行生产调度。 | [probe_schedule.py](../../apps/portal_api/src/portal_api/probe_schedule.py) · [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| P2 RT-09 | [语义缓存](http://localhost:8890/admin/routing?topic=RT-09) · `admin` | 独立联调 | 后台策略变更与审批测试，Swift 中文向量、Qdrant 与 LiteLLM 另做命中、租户隔离和并发合并实验，4 请求中 1 次生成。 | 语义服务仅在专项环境启用，未将该实验作为 8890 的默认缓存配置。 | [routing_policy.py](../../packages/gateway_ext/src/gateway_ext/routing_policy.py) · [routing](../../apps/portal_web/e2e/routing.e2e.ts) |

## 8 项原沙箱

| 编号 | 入口与账号 | 本次范围 | 核对与结果 | 仍需注意 | 代码与测试 |
|---|---|---|---|---|---|
| P1 POR-03 | [Playground](http://localhost:8890/admin/my/overview?topic=POR-03) · `demo` | 实机 | 客户使用真实虚拟令牌调用自托管模型。四个个人模型通过员工角色在原后台调用并核账，普通客户无个人模型权限。 | 客户虚拟令牌只显示一次，旧演示令牌须重新签发。 | [__init__.py](../../apps/portal_api/src/portal_api/personal/__init__.py) · [playground](../../apps/portal_web/e2e/playground.e2e.ts) · [个人实机](../../apps/portal_web/e2e/personal-lab.mjs) |
| P0 WAL-02 | [充值支付](http://localhost:8890/admin/payments?topic=WAL-02) · `admin` | 沙箱 | 开户后从零充值，核对支付回调、本地余额账、真实推理扣账和幂等。 | 无真实商户交易。 | [service.py](../../apps/portal_api/src/portal_api/payments/service.py) · [sandbox-payments](../../apps/portal_web/e2e/sandbox-payments.e2e.ts) |
| P1 WAL-05 | [发票管理](http://localhost:8890/admin/payments?topic=WAL-05) · `admin` | 沙箱 | 申请、受理、开票回执和查询。 | 未连接税务开票。 | [invoice.py](../../apps/portal_api/src/portal_api/invoice.py) · [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| P1 WAL-06 | [退款流程](http://localhost:8890/admin/refunds?topic=WAL-06) · `admin` | 沙箱 | 原单退款、冻结、审批、拒绝与退回，核对余额。 | 未执行银行退款。 | [approvals.py](../../apps/portal_api/src/portal_api/payments/approvals.py) · [sandbox-payments](../../apps/portal_web/e2e/sandbox-payments.e2e.ts) |
| P2 WAL-08 | [订阅套餐](http://localhost:8890/admin/plans?topic=WAL-08) · `admin` | 沙箱 | 余额订阅、升级抵扣、退订与赠额，核对本地账本。 | 外部资金仅测试。 | [offer_routes.py](../../apps/portal_api/src/portal_api/api/offer_routes.py) · [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| P2 WAL-10 | [自动充值](http://localhost:8890/admin/my/billing?topic=WAL-10) · `demo` | 沙箱 | 授权金额、日上限、余额不足和停用，验证自动补点边界。 | 未授权真实银行卡自动扣款。 | [point_refill.py](../../apps/portal_api/src/portal_api/point_refill.py) · [point-wallet](../../apps/portal_web/e2e/point-wallet.e2e.ts) · [余额实付](../../apps/portal_web/e2e/commerce.e2e.ts) |
| P1 OPE-07 | [套餐售卖与续费运营](http://localhost:8890/admin/plans?topic=OPE-07) · `admin` | 沙箱 | 套餐撤回、驳回、上架、续费、收入和下架。 | 未对外售卖。 | [offer_routes.py](../../apps/portal_api/src/portal_api/api/offer_routes.py) · [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| P2 OPE-02 | [增长工具](http://localhost:8890/admin/payments?topic=OPE-02) · `admin` | 沙箱 | 邀请、赠额、去重、防止重复领取和余额查询。 | 未发起真实营销活动。 | [redeem.py](../../apps/portal_api/src/portal_api/payments/redeem.py) · [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |

## 2 项外验

| 编号 | 入口与账号 | 本次范围 | 核对与结果 | 仍需注意 | 代码与测试 |
|---|---|---|---|---|---|
| P0 OPS-04 | [多活部署](http://localhost:8890/admin/runtime?topic=OPS-04) · `admin` | 需外验 | 两个 ClickHouse 副本和 Keeper 验证复制迁移，Valkey 主从与三哨兵选主、持续写入、切换后读回。 | 单机容器不证明异地多活。 | [ha-check.md](../../docs/verification/ha-check.md) · [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| P1 OPS-05 | [弹性伸缩](http://localhost:8890/admin/runtime?topic=OPS-05) · `admin` | 需外验 | 核对运行中心指标、扩缩容条件和缺测显示，持久演示不注入固定容量样本。 | 未实际调整生产集群副本。 | [scaling.py](../../apps/portal_api/src/portal_api/scaling.py) · [platform](../../apps/portal_web/e2e/platform.e2e.ts) |

## 10 项隔离实验

| 编号 | 入口与账号 | 本次范围 | 核对与结果 | 仍需注意 | 代码与测试 |
|---|---|---|---|---|---|
| P2 PRX-01 | [链式代理节点管理](http://localhost:8890/admin/runtime?topic=PRX-01) · `admin` | 隔离 | 离线节点档案、状态和记录查看。 | 未建立代理链。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 PRX-02 | [出口六阶段验证](http://localhost:8890/admin/runtime?topic=PRX-02) · `admin` | 隔离 | 分阶段核对结果和拒绝状态。 | 不发出实际出口探测。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 PRX-03 | [账号-IP 亲和绑定](http://localhost:8890/admin/runtime?topic=PRX-03) · `admin` | 隔离 | 核对绑定关系和冲突处理。 | 仅使用实验记录。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 PRX-04 | [代理健康与故障转移](http://localhost:8890/admin/runtime?topic=PRX-04) · `admin` | 隔离 | 故障样本和切换结果可查。 | 未切换真实网络出口。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 PRX-05 | [出口审计](http://localhost:8890/admin/runtime?topic=PRX-05) · `admin` | 隔离 | 检查审计时间线和脱敏结果。 | 无外部代理流量。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 SUB-01 | [订阅凭据保险箱](http://localhost:8890/admin/runtime?topic=SUB-01) · `admin` | 隔离 | 检查实验凭据状态与原文不可读。 | 真实个人密钥留在员工受控连接中。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 SUB-02 | [订阅协议适配器（净室）](http://localhost:8890/admin/runtime?topic=SUB-02) · `admin` | 隔离 | 核对实验适配器的范围与拒绝状态。 | 未开放订阅转售。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 SUB-03 | [账号池轮换与会话亲和](http://localhost:8890/admin/runtime?topic=SUB-03) · `admin` | 隔离 | 核对会话、轮换状态与停用边界。 | 未轮换真实账号池。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 SUB-04 | [配额跟踪与冷却](http://localhost:8890/admin/runtime?topic=SUB-04) · `admin` | 隔离 | 检查用量、冷却和到期样本。 | 不代表厂商实际套餐余量。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| P2 SUB-05 | [风控检测与退役](http://localhost:8890/admin/runtime?topic=SUB-05) · `admin` | 隔离 | 验证异常、拒绝与退役后的不可用状态。 | 未对真实账号下发退役。 | [offline_lab.py](../../apps/portal_api/src/portal_api/offline_lab.py) · [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |

## 复验与维护

- [运行环境](../../deploy/litellm/compose.local.yaml)以固定摘要运行代理，模型清单初始为空，LiteLLM 的 PostgreSQL 业务数据独立持久化。管理面仅在回环地址 58800 监听，本机 llama.cpp 在 58801，门户在 8890。推理入口不对外转发管理路径或管理凭据。接入模型为本机 Qwen2.5 0.5B Instruct 的量化权重，供功能验收。部署文件与服务密钥保留在仓库外的用户私有目录，使用现有本机“启动演示.command”启动即可。
- [服务启动器](../../deploy/litellm/start_local.py)负责本机进程、权重指纹、服务凭据与可用性核对。迁移到另一台机器需准备 Docker、llama.cpp、模型文件、数据库和服务密钥。后台不负责下载模型、管理操作系统或存放部署主密钥。平台日常流程不需要执行验收脚本。
- [真实代理验收](../../apps/portal_web/e2e/real-proxy.mjs)使用浏览器点击创建数据，无 SQL 造数。运行参数为 E2E_PORT、TEST_PROXY_ALIAS、TEST_PROXY_CHANNEL、TEST_PROXY_KEY_FILE。使用本机测试身份选择器，用隔离库依次执行 create、pricing、bind、check、onboard、customer、pay、unlisted、product、routing、capacity、play、observe、retire、unlisted。onboard 等仅在空白隔离库执行，已有账号与钱包时跳过。observe 使用 [OTLP 客户端](../../tools/e2e/trace_client.py) 执行真实请求并对照 Lens。程序只记录控件编号、状态与计量摘要。
- [全量入口](../../tools/ci/ha-services.sh)在准备好独立的 PostgreSQL、ClickHouse、Valkey、拒写 Valkey、S3 及真实代理后执行 `bash tools/ci/ha-services.sh full`。需要 PORTAL_TEST_ADMIN_URL、WORKER_TEST_CLICKHOUSE_URL、WORKER_TEST_VALKEY_URL、VALKEY_FAULT_TEST_URL、TEST_S3_URL、LITELLM_CONTRACT_URL 和 LITELLM_CONTRACT_KEY。拒写实例用 `--min-replicas-to-write 1` 且不挂副本。所有测试库与长期环境分离。常规浏览器使用独立的测试库和 5 个分组，另跑白牌、身份恢复和空库。发布构建不含点击插桩。
- 启动持久模式会恢复既有组织与部门的 LiteLLM 团队映射，不导入旧内存替身的令牌和模型。停用的历史样例可在旧账单中看到。本机登录使用测试身份选择器，只有在受信任本机上才适合使用。个人套餐只允许授权员工在内部使用，禁止用个人套餐对外提供普通客户渠道。
