# 枢衡 v1.9 功能与验收索引

> 本文保留重构基线。更新后的入口、演示角色和待补条件见[逐项核对](../../verification/shuheng-items.md)与[本轮测试记录](../../verification/shuheng-completion.md)。

[交付说明](README.md) · [验证证据](../../verification/shuheng-v19.md) · [原评审基线](../amtoken-v1.5/README.md)

依据 2026-12-20 正文。按域编排 164 项功能，保留 114 项业务子项、23 条流程、43 条验收场景、27 个产品视图和 12 个工程补充视图。文档中的编号用于追溯，不能换算成已交付数量。

## 功能清单

「已接入」指本轮已有代码与入口，「部分」注明实际边界。其余沿用原评审的复用、补强、新建、隔离判断，S1 至 S3 表示建议批次，E 只允许内部隔离环境。锚点为现有代码或最接近的对接处。实际验收按验证记录判定。

| 功能 | 名称 | 原优先级 | 阶段 | 工程判断 | 主视图 | 实施与验证重点 | 现状锚点 | 业务子项 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| GW-01 | OpenAI 兼容接口 | P0 | S1 | 复用 | P-04 | 对话、向量与模型清单逐端点回归，标识适用 SDK 及流式支持 | [G/hooks](../../../packages/gateway_ext/src/gateway_ext/hooks.py) | D01-1 |
| GW-02 | Anthropic 兼容接口 | P0 | S1 | 补强 | P-04 | 消息协议独测工具增量、停止原因与用量，失败项停用 | [G/launch](../../../packages/gateway_ext/src/gateway_ext/launch.py) | D01-2 |
| GW-03 | 协议转换引擎 | P0 | S1 | 补强 | P-14 | 适配器声明能力与字段映射，登记支持差异和契约版本 | [M/catalog](../../../packages/domain/src/gw_domain/catalog.py) | D01-3 |
| GW-04 | 流式转发 | P0 | S1 | 补强 | P-03 | 断连取消、首字节与已出量计费同验，观测取消结果 | [G/hooks](../../../packages/gateway_ext/src/gateway_ext/hooks.py) | D01-6 |
| GW-05 | 模型别名服务 | P0 | S1 | 复用 | P-13 | 别名发布后校验命中版本、旧客户端兼容与回退 | [G/release_routing](../../../packages/gateway_ext/src/gateway_ext/release_routing.py) | D01-7 |
| GW-06 | 接口版本管理 | P1 | S2 | 新建 | A01 | 建端点登记、双版本并行、租户试用与废弃公告 | [A/gateway_resources](../../../apps/portal_api/src/portal_api/gateway_resources.py) | D01-4 |
| GW-07 | 管理 OpenAPI/gRPC | P1 | S2 | 补强 | A01 | 管理接口分权和契约生成，按集成需求发布受限 gRPC 映射 | [A/openapi](../../../apps/portal_api/src/portal_api/openapi.py) | D01-2、D01-5 |
| GW-08 | 多模态接口族 | P1 | S2 | 补强 | P-14 | 保留重排，补图像及音频按张、时长核算与格式限制 | [M/catalog](../../../packages/domain/src/gw_domain/catalog.py) | D01-8 |
| GW-09 | 请求规范化 | P0 | S1 | 补强 | P-14 | 逐模型预检输入、窗口及默认参数，拒绝原因可查 | [G/routing](../../../packages/gateway_ext/src/gateway_ext/routing.py) | D01-1、D01-3 |
| GW-10 | 统一错误码与响应头规范 | P0 | S1 | 补强 | A03 | 规范错误、请求号、限制头和重试提示，原始错误按权限脱敏 | [G/hooks](../../../packages/gateway_ext/src/gateway_ext/hooks.py) | D01-1 |
| GW-11 | 请求幂等 | P1 | S2 | 新建 | A03 | 客户幂等键绑定请求摘要，重放查原状态，冲突拒绝 | [C/events](../../../packages/contracts/src/gw_contracts/events.py) | D01-1 |
| GW-12 | 结构化输出与工具调用一致性 | P1 | S2 | 补强 | P-03 | 工具、结构化输出逐协议对照，降级前明示差异 | [A/model_trial](../../../apps/portal_api/src/portal_api/model_trial.py) | D01-3 |
| GW-13 | 批量与异步任务 | P2 | S3 | 新建 | A01 | 文件归属、批次受理、取消、进度、按任务对账 | [A/gateway_resources](../../../apps/portal_api/src/portal_api/gateway_resources.py) | D01-8 |
| GW-14 | 三路径接入 | P1 | S2 | 部分 | A01 | 已有翻译、原生与受控透传入口。须逐协议验证鉴权、限流、断流结算与失败分支 | [G/hooks.py](../../../packages/gateway_ext/src/gateway_ext/hooks.py) | D01-2 |
| GW-15 | MCP/Agent 网关接入 | P2 | S3 | 部分 | A01 | 工具与代理资源可管。编码工具链全部标签、长任务计量待补 | [A/gateway_resources.py](../../../apps/portal_api/src/portal_api/gateway_resources.py) | D01-5 |
| GW-16 | 网关运行配置后台 | P1 | S2 | 部分 | P-25 | 差异、最近 30 天历史影响估算、仿真、复核、发布、回读与恢复。多副本逐个证明和定价联动待补 | [A/api/routing_routes.py](../../../apps/portal_api/src/portal_api/api/routing_routes.py) | D01-9 |
| CH-01 | 渠道 CRUD 与启停 | P0 | S1 | 复用 | P-13 | 新建、停用、恢复均显示影响范围和实际投影 | [A/channels](../../../apps/portal_api/src/portal_api/channels.py) | D02-1 |
| CH-02 | 渠道健康探测 | P0 | S1 | 补强 | P-13 | 分离主动拨测、真实错误率与样本不足，记录摘除恢复 | [A/channels](../../../apps/portal_api/src/portal_api/channels.py) | D02-3 |
| CH-03 | 模型目录 | P0 | S1 | 复用 | P-04 | 区分大模型、小模型、向量、重排，核对单位和可用版本 | [M/catalog](../../../packages/domain/src/gw_domain/catalog.py) | D02-2 |
| CH-04 | 双轨凭据建档 | P1 | S2 | 补强 | P-14 | 分开按量与授权套餐连接，校验端点、合同和禁止混用 | [A/release_models](../../../apps/portal_api/src/portal_api/release_models.py) | D02-4 |
| CH-05 | 上游凭证管理 | P0 | S1 | 补强 | P-14 | 密钥引用、到期提醒、轮换版本和生效回读，禁止明文返显 | [A/channels](../../../apps/portal_api/src/portal_api/channels.py) | D02-5、D05-4 |
| CH-06 | 渠道测试台 | P0 | S1 | 补强 | P-14 | 合成试跑分别报告协议、流式、计量和实际型号 | [A/model_trial](../../../apps/portal_api/src/portal_api/model_trial.py) | D02-1、D02-7 |
| CH-07 | 验真准入卡点 | P1 | S2 | 补强 | P-20 | 绑定部署版本与验真报告，过期或未通过时发布命令拒绝 | [A/service](../../../apps/portal_api/src/portal_api/probes/service.py) | D02-7 |
| CH-08 | 模型上下架流程 | P1 | S2 | 补强 | P-13 | 上下架前查依赖、替代渠道和公告，灰度回读失败可退 | [A/release_routes](../../../apps/portal_api/src/portal_api/api/release_routes.py) | D02-8 |
| CH-09 | 自托管渠道纳管 | P1 | S2 | 补强 | P-14 | 自托管采集并发、队列和容量，展示适配器状态 | [M/catalog](../../../packages/domain/src/gw_domain/catalog.py) | D02-6 |
| CH-10 | 上游余额/配额同步 | P1 | S2 | 新建 | P-13 | 余量接入、估算标记、更新时间、低水位告警及对账 | [A/release_models](../../../apps/portal_api/src/portal_api/release_models.py) | D02-4 |
| CH-11 | 上游价格同步 | P1 | S2 | 新建 | P-15 | 上游调价取证、差异测算、提案审批，禁止自动改售价 | [A/price_book](../../../apps/portal_api/src/portal_api/price_book.py) | D02-5 |
| CH-12 | 上架 SKU 管理 | P1 | S2 | 新建 | A04 | 统一单模型、组合与套餐上架校验，试用受合同约束 | [A/catalog](../../../apps/portal_api/src/portal_api/catalog.py) | D02-9 |
| CH-13 | 提供商日预算与动态限流 | P1 | S2 | 部分 | P-25 | 提供商日预算、动态份额与借用配置。跨实例饱和压测和限流精度待验 | [A/routing_policy.py](../../../apps/portal_api/src/portal_api/routing_policy.py) | D02-1 |
| RT-01 | 路由策略引擎 | P0 | S1 | 复用 | A02 | 原六种策略逐一保留，按版本验证偏好及运行值 | [A/routing_policy](../../../apps/portal_api/src/portal_api/routing_policy.py) | D03-1、D03-2 |
| RT-02 | 熔断器 | P0 | S1 | 补强 | A02 | 显示开路、半开、探活及抖动抑制，失败重开 | [G/routing_policy](../../../packages/gateway_ext/src/gateway_ext/routing_policy.py) | D03-3 |
| RT-03 | 重试与 failover | P0 | S1 | 补强 | A02 | 按错误类别和剩余时限约束次数，逐次展示转移结果 | [G/routing_policy](../../../packages/gateway_ext/src/gateway_ext/routing_policy.py) | D03-4 |
| RT-04 | 降级链 | P0 | S1 | 补强 | A02 | 同能力降级链防环，兜底响应打标，按产出结算 | [A/routing_policy](../../../apps/portal_api/src/portal_api/routing_policy.py) | D03-3 |
| RT-05 | 入口限流 | P0 | S1 | 补强 | P-17 | 校验组织、密钥、来源、模型四维及多节点限流 | [G/routing_capacity](../../../packages/gateway_ext/src/gateway_ext/routing_capacity.py) | D03-3 |
| RT-06 | 路由档位与标签路由 | P1 | S2 | 补强 | A02 | 地域和标签先过滤，再按租户选择省钱、均衡或质量 | [A/routing_policy](../../../apps/portal_api/src/portal_api/routing_policy.py) | D03-5 |
| RT-07 | 会话亲和 | P1 | S2 | 复用 | A02 | 验证同会话粘性、撤权和故障后重新选路 | [A/routing_policy](../../../apps/portal_api/src/portal_api/routing_policy.py) | D03-7 |
| RT-08 | 灰度分流 | P1 | S2 | 补强 | A02 | 增加租户灰度、稳定分群、指标比较与放量门槛 | [G/release_routing](../../../packages/gateway_ext/src/gateway_ext/release_routing.py) | D03-7 |
| RT-09 | 语义缓存 | P2 | S3 | 补强 | A02 | 复用缓存配置，补语义库真连、隔离、合并与命中计价 | [G/routing_policy](../../../packages/gateway_ext/src/gateway_ext/routing_policy.py) | D03-6 |
| RT-10 | 排队与削峰 | P1 | S2 | 新建 | A02 | 等待和快速失败二选一，显示排队上限及深度 | [G/routing_capacity](../../../packages/gateway_ext/src/gateway_ext/routing_capacity.py) | D03-3 |
| RT-11 | 超时预算编排 | P1 | S2 | 补强 | A02 | 连接、首字、总时限共用剩余时间，跨重试递减 | [A/routing_policy](../../../apps/portal_api/src/portal_api/routing_policy.py) | D03-4 |
| RT-12 | 成本感知路由 | P0 | S1 | 补强 | A02 | 可复算成本快照、硬过滤、候选评分和选择依据 | [G/routing](../../../packages/gateway_ext/src/gateway_ext/routing.py) | D03-8 |
| RT-13 | 复杂路由规则引擎 | P1 | S2 | 新建 | A02 | 受限规则编译、回放、影子、审批和灰度，S1 先留决策记录 | [A/routing_policy](../../../apps/portal_api/src/portal_api/routing_policy.py) | D03-9 |
| RT-14 | 质量-成本联合优化 | P2 | S3 | 新建 | A02 | 质量反馈、显式参与、探索成本归平台和自动停止 | [A/lens_eval](../../../apps/portal_api/src/portal_api/lens_eval.py) | D03-10 |
| RT-15 | 路由分组与虚拟模型 | P1 | S2 | 部分 | P-25 | 分组、候选和亲和策略。补多客户端发现、跨组重试和会话迁移验证 | [A/routing_simulation.py](../../../apps/portal_api/src/portal_api/routing_simulation.py) | D03-1 |
| IAM-01 | 租户体系 | P0 | S1 | 补强 | P-10 | 租户全周期按域校验数据、缓存、任务及导出隔离 | [A/authz](../../../apps/portal_api/src/portal_api/authz.py) | D04-1 |
| IAM-02 | 认证中心 | P0 | S1 | 补强 | A12 | 复用双域 OIDC，补多因素、联合登录与异常会话核验 | [A/auth](../../../apps/portal_api/src/portal_api/auth.py) | D04-2 |
| IAM-03 | RBAC 角色模型 | P0 | S1 | 补强 | P-11 | 六角色模板映射到现有功能点与资源范围，禁止默认增权 | [A/console_menu](../../../apps/portal_api/src/portal_api/console_menu.py) | D04-3、D11-4 |
| IAM-04 | ABAC 策略引擎 | P0 | S1 | 补强 | P-11 | 部门、时段、地域、模型等属性合取，统一解释拒绝原因 | [A/authz](../../../apps/portal_api/src/portal_api/authz.py) | D04-3 |
| IAM-05 | 用户管理界面 | P0 | S1 | 补强 | P-10 | 成员、权限、配额、用量聚合和批量部分失败复查 | [A/staff_routes](../../../apps/portal_api/src/portal_api/api/staff_routes.py) | D04-4、D04-5 |
| IAM-06 | 组织层级 | P1 | S2 | 补强 | P-10 | 组织、团队、项目、应用四级关系，S1 先打通归属与授权 | [A/models](../../../apps/portal_api/src/portal_api/models.py) | D04-6 |
| IAM-07 | 实名与目录同步 | P0 | S1 | 补强 | P-10 | 实名复用，目录增量同步、停用、令牌回收及失败追踪 | [A/offboarding](../../../apps/portal_api/src/portal_api/offboarding.py) | D04-7 |
| IAM-08 | 权限审计与复核 | P0 | S1 | 补强 | P-18 | 授权复核快照贯通主体、模型与资金归属 | [A/audit](../../../apps/portal_api/src/portal_api/audit.py) | D04-8 |
| IAM-09 | 会话与设备管理 | P1 | S2 | 新建 | A12 | 设备列表、登录提醒、远程注销与可信设备撤销 | [A/auth](../../../apps/portal_api/src/portal_api/auth.py) | D04-5 |
| IAM-10 | JWT 认证与 break-glass | P1 | S2 | 部分 | P-11 | 沿用短时令牌验签。SSO 故障时双人应急授权、过期自动撤权和演练未实现 | [A/auth.py](../../../apps/portal_api/src/portal_api/auth.py) | D04-2 |
| KEY-01 | Key 生命周期 | P0 | S1 | 复用 | P-05 | 签发仅显一次，核对暂停、到期、吊销及投影失败 | [A/projection](../../../apps/portal_api/src/portal_api/projection.py) | D05-1 |
| KEY-02 | Key 级策略 | P0 | S1 | 复用 | P-06 | 保留模型、来源、预算、速率、并发与临时增额 | [A/key_policy_routes](../../../apps/portal_api/src/portal_api/api/key_policy_routes.py) | D05-2 |
| KEY-03 | Key 监控告警 | P0 | S1 | 补强 | P-05 | 单钥消耗趋势、异常原因、到期和投递状态 | [A/alerts](../../../apps/portal_api/src/portal_api/alerts.py) | D05-3 |
| KEY-04 | 双 Key 平滑轮换 | P1 | S2 | 新建 | P-05 | 双钥重叠期、迁移进度和旧钥自动撤销 | [A/token_issue](../../../apps/portal_api/src/portal_api/token_issue.py) | D05-1 |
| KEY-05 | 泄露应急处置 | P1 | S2 | 补强 | P-05 | S1 先做紧急吊销与传播回执，后补批量遏制与换发 | [A/projection](../../../apps/portal_api/src/portal_api/projection.py) | D05-5 |
| KEY-06 | 临时凭证 | P2 | S3 | 新建 | P-06 | 短期凭证限制权限、过期与撤销，区别临时预算 | [A/token_issue](../../../apps/portal_api/src/portal_api/token_issue.py) | D05-6 |
| KEY-07 | 密钥环境与分组 | P1 | S2 | 补强 | P-05 | 测试与生产强隔离，分组标签和费用分别展示 | [A/key_policy_routes](../../../apps/portal_api/src/portal_api/api/key_policy_routes.py) | D05-2 |
| KEY-08 | 密钥策略钩子与命名规范 | P1 | S2 | 已接入 | P-25 | 新签发命名与上限、变更上限、令牌 ID 摘要。存量凭证不自动收紧，未开放任意脚本 | [A/key_rules.py](../../../apps/portal_api/src/portal_api/key_rules.py) | D05-2 |
| BIL-01 | 逐调用计量 | P0 | S1 | 复用 | A03 | 逐调用核实输入、输出、缓存、渠道和版本，缺量显式标记 | [C/events](../../../packages/contracts/src/gw_contracts/events.py) | D06-1、D06-8 |
| BIL-02 | 计价公式引擎 | P0 | S1 | 复用 | P-16 | 现有微元价格以黄金算例锁定，界面逐项解释计算 | [M/pricing](../../../packages/domain/src/gw_domain/pricing.py) | D06-2 |
| BIL-03 | 计费流水 | P0 | S1 | 复用 | P-08 | 预扣号串联计量与复式账，重复投递只入一次 | [W/settlement](../../../apps/portal_worker/src/portal_worker/settlement.py) | D06-3、D07-3 |
| BIL-04 | 账单与导出 | P0 | S1 | 补强 | P-08 | 汇总到逐笔可追，实时与已封账分列，异步导出 | [A/credit](../../../apps/portal_api/src/portal_api/credit.py) | D06-3 |
| BIL-05 | 成本分摊引擎 | P0 | S1 | 补强 | A07 | 明细归属到应用，分摊前后合计守恒，S3 扩共享规则 | [A/governance](../../../apps/portal_api/src/portal_api/governance.py) | D06-4 |
| BIL-06 | 定价灰度与回滚 | P1 | S2 | 补强 | P-16 | 补租户灰度、排期、回放、撤回和生效回执 | [A/price_book](../../../apps/portal_api/src/portal_api/price_book.py) | D06-5 |
| BIL-07 | 成本收益看板 | P1 | S2 | 补强 | A10 | 区分渠道成本、成交价、未知成本及毛利异常 | [W/settlement](../../../apps/portal_worker/src/portal_worker/settlement.py) | D06-6、D06-8 |
| BIL-08 | 缓存/峰谷/套餐计价 | P1 | S2 | 补强 | P-16 | 缓存、峰谷、阶梯与套餐叠加按版本试算 | [M/pricing](../../../packages/domain/src/gw_domain/pricing.py) | D06-7 |
| BIL-09 | 调账工作台 | P1 | S2 | 补强 | A07 | 争议发起、双人复核、冲正与原单互查 | [A/ledger](../../../apps/portal_api/src/portal_api/ledger.py) | D06-9 |
| BIL-10 | 每日对账 | P0 | S1 | 补强 | A07 | 逐笔找缺单、重复和差额，冻结异常项而非总额抵销 | [A/maintenance](../../../apps/portal_api/src/portal_api/maintenance.py) | D06-3、D06-9 |
| BIL-11 | 计费规则规范 | P0 | S1 | 补强 | P-16 | 版本化单位、币种、失败收费和舍入说明 | [M/money](../../../packages/domain/src/gw_domain/money.py) | D06-2 |
| BIL-12 | 账单订阅与预算预测 | P1 | S2 | 新建 | P-08 | 订阅月账单与预算预测，记录投递与预测依据 | [A/notifications](../../../apps/portal_api/src/portal_api/notifications.py) | D06-3 |
| BIL-13 | 计费↔点点换算规则引擎 | P0 | S1 | 部分 | P-16 | 审批版本支持换算和舍入留痕。渠道、时段、客户组为版本统一系数，尚未引入实时分段阶梯 | [M/points.py](../../../packages/domain/src/gw_domain/points.py) | D06-10 |
| BIL-14 | 组合模型计费 | P1 | S2 | 新建 | A04 | 父调用统一计价，成员成本逐次归集，降级按产出 | [W/settlement](../../../apps/portal_worker/src/portal_worker/settlement.py) | D06-11 |
| BIL-15 | 点点价目与汇率管理 | P0 | S1 | 部分 | P-15 | 与价目共用版本。30 天最多 5,000 条回放，保留尾差。独立汇率和退款批次待补 | [A/point_replay.py](../../../apps/portal_api/src/portal_api/point_replay.py) | D06-10 |
| BIL-16 | tag 预算与程序化 spend 报告 | P1 | S2 | 部分 | P-27 | 受信令牌标签快照、按组织共享预算、报表与 CSV。待补必填元数据模板与跨组织合并报告 | [C/customer_management.py](../../../packages/contracts/src/gw_contracts/customer_management.py) | D06-4 |
| CUS-01 | 客户三级模型 | P1 | S2 | 已接入 | P-27 | 平台组织、团队、成员与引擎 Team、令牌映射。超过五个实体的功能回归不等同容量压测 | [A/api/customer_management_routes.py](../../../apps/portal_api/src/portal_api/api/customer_management_routes.py) | D07-11 |
| CUS-02 | 客户归因口径 | P1 | S2 | 已接入 | P-27 | 双前缀、受信令牌校验、强制归因和隔离队列。旧客户默认以令牌归属处理 | [G/downstream.py](../../../packages/gateway_ext/src/gateway_ext/downstream.py) | D07-11 |
| CUS-03 | 客户预算与通知 | P1 | S2 | 已接入 | P-27 | 组织、成员、标签周期预算和增量限流，期中幂等重置与回执。签名外发为模拟验证 | [W/customer_management.py](../../../apps/portal_worker/src/portal_worker/customer_management.py) | D07-11 |
| CUS-04 | 客户管理配置台 | P1 | S2 | 已接入 | P-27 | 目录管理、分配、账单版本、组织级用量与导出。全量历史需接归档 | [F/CustomerManagementPage.vue](../../../apps/portal_web/src/views/ops/CustomerManagementPage.vue) | D07-11 |
| WAL-01 | 余额账户 | P0 | S2 | 复用 | P-09 | 实付、赠送、冻结、可用与授信分列，余额核对 | [C/ledger_store](../../../packages/contracts/src/gw_contracts/ledger_store.py) | D07-1、D07-3 |
| WAL-02 | 充值支付 | P0（运营） | S2 | 复用 | P-09 | 验签、补单、转账核销及重复回调沙箱回归 | [A/service](../../../apps/portal_api/src/portal_api/payments/service.py) | D07-1、D07-4 |
| WAL-03 | 预警与停服 | P0 | S2 | 补强 | P-09 | S1 做预算分级提示，S2 联动欠费停复机且保留人工冻结 | [A/alerts](../../../apps/portal_api/src/portal_api/alerts.py) | D07-2 |
| WAL-04 | 预扣与硬拦截 | P0 | S2 | 补强 | P-09 | 预扣、余额、令牌和并发购买共享可用量，S1 先做内控预算 | [C/billing_state](../../../packages/contracts/src/gw_contracts/billing_state.py) | D07-2、D07-3 |
| WAL-05 | 发票管理 | P1 | S2 | 新建 | P-08 | 客户发票申请、开具、红冲及勾稽，隔离供应商凭证 | [A/invoice](../../../apps/portal_api/src/portal_api/invoice.py) | D07-5 |
| WAL-06 | 退款流程 | P1 | S2 | 补强 | P-09 | 原路退款、在途冻结、失败冲正和批次追溯 | [A/approvals](../../../apps/portal_api/src/portal_api/payments/approvals.py) | D07-6 |
| WAL-07 | 兑换码系统 | P2 | S3 | 复用 | A10 | 保留兑换码，复核并发核销、到期和防刷 | [A/redeem](../../../apps/portal_api/src/portal_api/payments/redeem.py) | D07-7 |
| WAL-08 | 订阅套餐 | P2 | S3 | 补强 | A04 | 存量套餐保留，S2 先做新套餐，S3 补通用订阅运营 | [A/plans](../../../apps/portal_api/src/portal_api/plans.py) | D07-8 |
| WAL-09 | 企业授信与后付费 | P1 | S2 | 补强 | P-08 | 运营首发包含授信、账期、催收、分级停服与解封演练 | [A/credit](../../../apps/portal_api/src/portal_api/credit.py) | D07-1 |
| WAL-10 | 自动充值 | P2 | S3 | 新建 | P-09 | 授权、阈值、日上限、撤销与失败通知，仅沙箱验收 | [A/limits](../../../apps/portal_api/src/portal_api/payments/limits.py) | D07-1 |
| WAL-11 | 点点账户 | P0 | S1 | 部分 | P-09 | 新增按请求版本写入的影子点数。实扣沿用套餐、赠送、实付和授信，独立点点钱包与到期批次尚未上线 | [W/settlement.py](../../../apps/portal_worker/src/portal_worker/settlement.py) | D07-9 |
| WAL-12 | 套餐 SKU 与额度池 | P0 | S2 | 补强 | A04 | 增加点点桶、周期重置、加量包、升降级与退订 | [M/plans](../../../packages/domain/src/gw_domain/plans.py) | D07-10 |
| SEC-01 | 速率限制配置台 | P0 | S1 | 补强 | P-17 | 限流作用域、冲突及生效前后值可查 | [A/key_policy_routes](../../../apps/portal_api/src/portal_api/api/key_policy_routes.py) | D08-1 |
| SEC-02 | 访问管控策略 | P0 | S1 | 补强 | P-17 | 来源网段扩展到地域、时段、接口和命中记录 | [G/source_ip](../../../packages/gateway_ext/src/gateway_ext/source_ip.py) | D08-2 |
| SEC-03 | 加密与脱敏 | P0 | S1 | 补强 | A08 | 密钥托管核验、传输配置与脱敏证据只读 | [C/content_archive](../../../packages/contracts/src/gw_contracts/content_archive.py) | D08-3 |
| SEC-04 | 内容审核联动 | P0（对外） | S2 | 补强 | P-17 | 审核输入、流式输出、截断、申诉和计量联合回归 | [G/moderation](../../../packages/gateway_ext/src/gateway_ext/moderation.py) | D08-4 |
| SEC-05 | 注入与 DLP | P1 | S2 | 补强 | P-17 | 校验注入、敏感数据、外部审查失效和放行边界 | [A/gateway_resources](../../../apps/portal_api/src/portal_api/gateway_resources.py) | D08-5 |
| SEC-06 | 合规义务台账 | P0（对外） | S2 | 补强 | A08 | S1 先建台账，S2 对外开通前核验证明、时效和责任人 | [A/compliance](../../../apps/portal_api/src/portal_api/compliance.py) | D08-6 |
| SEC-07 | 风控引擎 | P1 | S2 | 新建 | P-17 | 注册、支付、调用联动风控，误判可复核 | [A/moderation](../../../apps/portal_api/src/portal_api/moderation.py) | D08-7 |
| SEC-08 | 合规报表 | P1 | S2 | 补强 | A08 | 按审查口径生成证据包，记录授权、取用和有效期 | [A/retention_evidence](../../../apps/portal_api/src/portal_api/retention_evidence.py) | D08-8 |
| SEC-09 | 安全策略版本化与仿真 | P1 | S2 | 新建 | P-17 | 策略差异、脱敏仿真、误拦统计与上一版恢复 | [A/gateway_resources](../../../apps/portal_api/src/portal_api/gateway_resources.py) | D08-2 |
| SEC-10 | 护栏策略编排 | P1 | S2 | 部分 | P-17 | 审核、模型护栏已接入。多范围绑定优先级、四种模式和冷启动拒绝矩阵待验证 | [G/lens_guard.py](../../../packages/gateway_ext/src/gateway_ext/lens_guard.py) | D08-4 |
| OBS-01 | 调用日志检索 | P0 | S1 | 复用 | A03 | 保留多维检索和逐次尝试，标记正文可见性与缺报 | [A/insight_routes](../../../apps/portal_api/src/portal_api/api/insight_routes.py) | D09-1 |
| OBS-02 | 指标看板 | P0 | S1 | 补强 | P-07 | 统一请求数、尝试数、成功率、首字、生成速度和费用口径 | [A/insight_routes](../../../apps/portal_api/src/portal_api/api/insight_routes.py) | D09-2 |
| OBS-03 | 操作审计日志 | P0 | S1 | 复用 | P-18 | 写入与敏感读审计联查，脱敏展示前后值和证据 | [A/audit](../../../apps/portal_api/src/portal_api/audit.py) | D09-3 |
| OBS-04 | OTel 追踪 | P1 | S2 | 补强 | A09 | S1 先做关联查询，S2 补跨服务追踪和上下游语义 | [A/lens_traces](../../../apps/portal_api/src/portal_api/lens_traces.py) | D09-4 |
| OBS-05 | 留存策略引擎 | P0 | S1 | 补强 | A08 | 六类策略、保全、签核和执行证据可核对，销毁只读 | [A/retention](../../../apps/portal_api/src/portal_api/retention.py) | D09-5 |
| OBS-06 | 回放与导出 | P1 | S2 | 补强 | P-18 | S1 做授权的脱敏关联回放，S2 补评测固化与受控导出 | [A/content](../../../apps/portal_api/src/portal_api/content.py) | D09-6 |
| OBS-07 | 质量抽检 | P2 | S3 | 补强 | A09 | 沿用评测与反馈，补渠道质量抽检闭环 | [A/lens_eval](../../../apps/portal_api/src/portal_api/lens_eval.py) | D09-7 |
| OBS-08 | 日志采样与全量策略 | P0 | S1 | 补强 | A08 | 计量和审计全量，正文按租户采样与保全，显示覆盖率 | [A/retention_capture](../../../apps/portal_api/src/portal_api/retention_capture.py) | D09-5 |
| OBS-09 | 单调用诊断瀑布 | P1 | S2 | 补强 | A03 | S1 先可见失败与选路，逐步补齐各段耗时、费用与缺口 | [C/request_trace](../../../packages/contracts/src/gw_contracts/request_trace.py) | D09-4 |
| OBS-10 | 团队级日志路由与 opt-out | P1 | S2 | 部分 | P-27 | 组织对应的 Team 可退出 Langfuse，站内计费和审计保留。子团队独立目的地和合规导出包待补 | [G/observability.py](../../../packages/gateway_ext/src/gateway_ext/observability.py) | D09-5 |
| OBS-11 | 智能观测层（Lens 净室复刻） | P1 | S2 | 已接入 | P-26 | 四类信号和会话证据。ClickHouse 本地实测，Prometheus 与 Langfuse 接口契约模拟 | [A/lens_intelligence.py](../../../apps/portal_api/src/portal_api/lens_intelligence.py) | D09-8 |
| OBS-12 | 观测-策略闭环 | P1 | S2 | 部分 | P-26 | 护栏建议送审批中心、异人审批、回读和回滚。路由与价目调整需在对应模块重新提交 | [A/lens_policy.py](../../../apps/portal_api/src/portal_api/lens_policy.py) | D09-8 |
| OPS-01 | 失败分析面板 | P0 | S1 | 复用 | P-19 | 失败聚合下钻尝试和任务历史，标明最近成功时间 | [A/run_center](../../../apps/portal_api/src/portal_api/run_center.py) | D10-1 |
| OPS-02 | 告警中心 | P0 | S1 | 补强 | P-19 | 多级阈值、去重、静默、恢复通知和确认责任人 | [A/alerts](../../../apps/portal_api/src/portal_api/alerts.py) | D10-2 |
| OPS-03 | 自动诊断与预案 | P1 | S2 | 补强 | P-19 | 诊断给出预案及执行证据，业务重试有白名单，扩容只读 | [A/run_center](../../../apps/portal_api/src/portal_api/run_center.py) | D10-3 |
| OPS-04 | 多活部署 | P0 | S1 | 补强 | P-19 | 展示故障域、转移与演练实测，未演练不得标绿 | [V/ha-check](../../../docs/verification/ha-check.md) | D10-4 |
| OPS-05 | 弹性伸缩 | P1 | S2 | 新建 | P-19 | 只读展示扩缩策略、容量、触发事件与失败 | [A/component_routes](../../../apps/portal_api/src/portal_api/api/component_routes.py) | D10-5 |
| OPS-06 | 发布与回滚 | P1 | S2 | 补强 | P-19 | 业务发布可回退，基础设施发布仅观察变更及版本差异 | [A/release_routes](../../../apps/portal_api/src/portal_api/api/release_routes.py) | D10-6 |
| OPS-07 | 备份演练 | P1 | S2 | 补强 | P-19 | 备份、最近恢复演练、恢复点与耗时证据，只读 | [V/ha-check](../../../docs/verification/ha-check.md) | D10-7 |
| OPS-08 | 公共状态页 | P1 | S2 | 新建 | P-23 | 公共组件、事件时间线、维护和订阅，发布前脱敏 | [A/notifications](../../../apps/portal_api/src/portal_api/notifications.py) | D10-2 |
| POR-01 | Portal 首页 | P0 | S1 | 复用 | P-01 | 品牌首页、模型浏览和开户引导统一登录 | [F/MarketplacePage](../../../apps/portal_web/src/views/MarketplacePage.vue) | D11-1 |
| POR-02 | 概览仪表盘 | P0 | S1 | 补强 | P-02 | 角色落地及状态下钻，保留组织、项目和时间 | [F/OverviewPage](../../../apps/portal_web/src/views/customer/OverviewPage.vue) | D11-2 |
| POR-03 | Playground | P1 | S2 | 新建 | P-03 | S1 首调最小试用，S2 并排比较、流式计量及代码生成 | [A/model_trial](../../../apps/portal_api/src/portal_api/model_trial.py) | D11-3 |
| POR-04 | 文档中心 | P1 | S1 | 补强 | P-22 | 端点、SDK、错误恢复、版本和最小接入示例 | [A/openapi](../../../apps/portal_api/src/portal_api/openapi.py) | D11-3 |
| POR-05 | 审批流引擎 | P1 | S2 | 补强 | P-24 | 差异、职责分离、逾期升级、业务生效和失效分开 | [A/approvals](../../../apps/portal_api/src/portal_api/approvals.py) | D11-5 |
| POR-06 | 消息中心 | P1 | S2 | 补强 | P-21 | 投递偏好、公告已读、重试与可授权深链 | [A/notifications](../../../apps/portal_api/src/portal_api/notifications.py) | D11-6 |
| POR-07 | 全局命令面板 | P2 | S3 | 补强 | P-02 | 在菜单搜索上增加授权对象检索与键盘入口 | [F/WorkspaceNav](../../../apps/portal_web/src/WorkspaceNav.vue) | D11-4 |
| POR-08 | 新手引导与任务清单 | P1 | S2 | 新建 | P-02 | S1 首调清单，S2 上下文帮助和完成率 | [F/OverviewPage](../../../apps/portal_web/src/views/customer/OverviewPage.vue) | D11-3 |
| POR-09 | 统一管理后台扩展 | P1 | S2 | 已接入 | P-02 | 三视图共用角色菜单。概览可按天和指标下钻。白牌不暴露关闭的内控页 | [F/OverviewPage.vue](../../../apps/portal_web/src/views/ops/OverviewPage.vue) | D11-7 |
| FIN-01 | 四级预算 | P0（内控） | S1 | 补强 | P-12 | 组织、团队、项目、密钥同请求硬闸，应用单独归属 | [A/budget_guard](../../../apps/portal_api/src/portal_api/budget_guard.py) | D12-1 |
| FIN-02 | 归属治理 | P1 | S2 | 补强 | A07 | 强制标签，归属不明入待认领队列，不分摊 | [A/governance](../../../apps/portal_api/src/portal_api/governance.py) | D12-2 |
| FIN-03 | Showback 报表 | P1 | S2 | 补强 | A07 | 成本周月报、波动、应用排名、异常与建议下钻 | [A/cost_report](../../../apps/portal_api/src/portal_api/cost_report.py) | D12-3 |
| FIN-04 | Chargeback 结算 | P2 | S3 | 补强 | A07 | 冻结、清单、财务导出、回执与差额调整，按团队启用 | [A/governance](../../../apps/portal_api/src/portal_api/governance.py) | D12-4 |
| FIN-05 | 共享成本分摊 | P2 | S3 | 新建 | A07 | 均摊、定比、变比试算和守恒，分列平台费与推理费 | [A/governance](../../../apps/portal_api/src/portal_api/governance.py) | D12-5 |
| FIN-06 | 优化建议引擎 | P1 | S2 | 补强 | A09 | 从用量异常生成可复核建议，量化采纳后效果 | [A/lens_review](../../../apps/portal_api/src/portal_api/lens_review.py) | D12-6 |
| FIN-07 | 预算审批流 | P1 | S2 | 补强 | P-12 | 预算申请、调整、复核、版本差异和生效确认 | [A/approvals](../../../apps/portal_api/src/portal_api/approvals.py) | D12-1 |
| VER-01 | 探针题库管理 | P1 | S2 | 复用 | P-20 | 题库版本、合成样本、授权与基准复查 | [A/banks](../../../apps/portal_api/src/portal_api/probes/banks.py) | D13-1、D13-2 |
| VER-02 | 准入测试流水线 | P1 | S2 | 补强 | P-20 | 直连基线、多维测试、报告复核与发布门禁 | [A/service](../../../apps/portal_api/src/portal_api/probes/service.py) | D13-1 |
| VER-03 | 持续抽检调度 | P1 | S2 | 复用 | P-20 | 抽检周期、失败历史及复测回归 | [A/probe_schedule](../../../apps/portal_api/src/portal_api/probe_schedule.py) | D13-2 |
| VER-04 | 混入检测 | P1 | S2 | 补强 | P-20 | 重复测评分布、异常比例、样本不足与人工判定 | [A/service](../../../apps/portal_api/src/portal_api/probes/service.py) | D13-3 |
| VER-05 | 处置联动 | P1 | S2 | 补强 | P-20 | 报警、隔离、仲裁、复测和恢复均追踪版本 | [A/service](../../../apps/portal_api/src/portal_api/probes/service.py) | D13-5 |
| VER-06 | 验真公示页 | P2 | S3 | 新建 | P-04 | 仅展示批准的结论、版本、时间和适用范围 | [A/service](../../../apps/portal_api/src/portal_api/probes/service.py) | D13-4 |
| VER-07 | 验真基线版本管理 | P1 | S2 | 补强 | P-20 | 升版触发基线重建，归档前版并阻断旧报告复用 | [A/banks](../../../apps/portal_api/src/portal_api/probes/banks.py) | D13-1 |
| OPE-01 | 客户管理 | P2 | S3 | 补强 | A05 | 现有开户与组织不停用，补客户分层、商机和跟进 | [A/customer](../../../apps/portal_api/src/portal_api/customer.py) | D14-1 |
| OPE-02 | 增长工具 | P2 | S3 | 新建 | A10 | 邀请、试用、奖励、反滥用与申诉 | [A/redeem](../../../apps/portal_api/src/portal_api/payments/redeem.py) | D14-2 |
| OPE-03 | 工单系统 | P1 | S2 | 新建 | P-21 | 受理、分级、分派、超时和结案，串联调用与赔付 | [A/notifications](../../../apps/portal_api/src/portal_api/notifications.py) | D14-3 |
| OPE-04 | 开放平台管理 | P2 | S3 | 新建 | A10 | 第三方应用审批、配额、接口契约与分成核对 | [A/openapi](../../../apps/portal_api/src/portal_api/openapi.py) | D14-4 |
| OPE-05 | 经营看板 | P1 | S2 | 补强 | A10 | 渠道损益、套餐摊销与缺成本明细，区分内部外售 | [A/governance](../../../apps/portal_api/src/portal_api/governance.py) | D14-5 |
| OPE-06 | SLA 赔付自动化 | P2 | S3 | 新建 | A10 | 按事件影响试算、审批与幂等补偿 | [A/approvals](../../../apps/portal_api/src/portal_api/approvals.py) | D14-3 |
| OPE-07 | 套餐售卖与续费运营 | P1 | S2 | 新建 | A04 | 试用、购买、续费提醒、折算、退订及到期迁移 | [A/plans](../../../apps/portal_api/src/portal_api/plans.py) | D14-6 |
| PRX-01 | 链式代理节点管理 | P2 | E | 隔离 | A11 | 网络节点、审批记录与信任状态只读，配置归运维 | [隔离部署](../../../deploy/helm/gateway-platform/templates/experiment.yaml) | D15-2 |
| PRX-02 | 出口六阶段验证 | P2 | E | 隔离 | A11 | 展示获批网络连通性验证、证据时效和复检结论 | [A/run_center](../../../apps/portal_api/src/portal_api/run_center.py) | D15-2 |
| PRX-03 | 账号-IP 亲和绑定 | P2 | E | 隔离 | A11 | 出口绑定与变更复核，未通过前阻断 | [G/experiment](../../../packages/gateway_ext/src/gateway_ext/experiment.py) | D15-2 |
| PRX-04 | 代理健康与故障转移 | P2 | E | 隔离 | A11 | 展示网络健康和切换结果，异常停止调用 | [A/run_center](../../../apps/portal_api/src/portal_api/run_center.py) | D15-2 |
| PRX-05 | 出口审计 | P2 | E | 隔离 | A11 | 受控查询与审批导出，独立留存和追溯 | [A/audit](../../../apps/portal_api/src/portal_api/audit.py) | D15-2 |
| SUB-01 | 订阅凭据保险箱 | P2 | E | 隔离 | A11 | 授权凭据托管状态、过期提醒和停用，禁止明文访问 | [A/experiment_guard](../../../apps/portal_api/src/portal_api/experiment_guard.py) | D15-1 |
| SUB-02 | 订阅协议适配器（净室） | P2 | E | 隔离 | A11 | 仅评估获准接口及版本回归，不复制第三方实现 | [G/experiment](../../../packages/gateway_ext/src/gateway_ext/experiment.py) | D15-1 |
| SUB-03 | 账号池轮换与会话亲和 | P2 | E | 隔离 | A11 | 展示授权范围、会话归属和分配记录 | [G/experiment](../../../packages/gateway_ext/src/gateway_ext/experiment.py) | D15-3 |
| SUB-04 | 配额跟踪与冷却 | P2 | E | 隔离 | A11 | 余量标记为估算，限额即暂停，恢复需复核 | [A/run_center](../../../apps/portal_api/src/portal_api/run_center.py) | D15-3 |
| SUB-05 | 风控检测与退役 | P2 | E | 隔离 | A11 | 风险告警、停用、影响面和退役记录 | [A/experiment_guard](../../../apps/portal_api/src/portal_api/experiment_guard.py) | D15-3 |

## 页面地图

路径以管理工作台 `/admin/` 为根，公开页另列。拟增项未开放。一个页面可以同时承接多个角色或场景。

| 编号 | 视图 | 分组 | 现有或拟增路径 | 入口与下一步 | 关键状态 |
| --- | --- | --- | --- | --- | --- |
| P-01 | 门户首页 | 公开 | `/models` | 品牌与公告→开户或模型市场 | 未开户保留所选模型 |
| P-02 | 概览仪表盘 | 首页 | `overview`、`my/overview` | 七日指标、趋势、待审批或组织余额→明细 | 区分暂无记录、未上报和范围受限 |
| P-03 | Playground | 接入 | 拟增 `playground` | 选模型→参数与授权→对比→接入代码 | 中断显示已产出和预计费用，结算后回填 |
| P-04 | 模型市场 | 接入 | `my/models` | 模型市场→能力与价格→试用或文档 | 不可用显示限制，复制网关别名 |
| P-05 | API 密钥列表 | 接入 | `my/tokens`、`key-policies` | 令牌或告警→影响预览→换发 | 恢复与吊销分开，节点传播可追踪 |
| P-06 | 密钥创建向导 | 接入 | 拟增 `keys/new` | 用途→策略→一次签发 | 草稿不存密钥，关闭前确认已安全保存 |
| P-07 | 用量分析 | 观测 | `insights`、`my/usage` | 概览→趋势与范围→请求诊断 | 数据截止时间、缺失区间、导出同口径 |
| P-08 | 账单中心 | 资金 | `statements`、`my/billing` | 汇总→维度→流水→请求与申诉 | 应收、实付、授信、调账和票据分列 |
| P-09 | 钱包充值 | 资金 | `payments`、`refunds`、`my/billing` | 余额→充值或退款→订单与批次 | 回调未知查原单，提示停服原因 |
| P-10 | 成员与组织 | 组织 | `departments`、`employees`、`my/members`、`system/accounts` | 组织→团队→项目→应用→成员与令牌 | 离职回收逐项展示，失败可追查 |
| P-11 | 角色与策略 | 组织 | `system/roles` | 角色模板→范围→有效权限预览 | 越权组合即时阻断，变更显示版本 |
| P-12 | 预算管理 | 组织 | `departments` | 选择范围→使用与预扣→调额审批 | 低于已用量提示影响，展示传播进度 |
| P-13 | 渠道管理 | 供给 | `channels` | 健康或接入→选择部署→测试台 | 按量、授权套餐和内部实验分区禁止混选 |
| P-14 | 渠道详情/测试台 | 供给 | `channels` | 连接→能力与合同→试跑→验真→发布 | 失败定位具体字段，回读不符阻止放量 |
| P-15 | 定价管理 | 供给 | `price-books` | 选择商品→查看生效价与差异→拟价并排期 | 生效、灰度和草稿分别标示 |
| P-16 | 定价编辑器 | 供给 | `price-books` | 因子与汇率→典型调用试算→历史回放→送审 | 右侧显示影响客户、成本、收入、毛利 |
| P-17 | 安全策略 | 治理 | `moderation`、`gateway` | 策略组→模拟命中→审批→发布→复核 | 脱敏样本、防误拦与版本恢复 |
| P-18 | 审计检索 | 治理 | `system/audit`、`content-access` | 查询→授权证据→审批导出 | 无正文权限仅见元数据，下载过期重审 |
| P-19 | 运维监控 | 运行 | `runtime`、`integrations` | 失败→任务历史→诊断与受控重试 | 过期、部分成功和失联分列，基础设施只读 |
| P-20 | 验真中心 | 供给 | `channels` | 题库→基线→抽检报告→仲裁与复测 | 版本不匹配不可复用，保留原报告 |
| P-21 | 工单与消息 | 首页 | `my/notifications`、`sms` | 事件→工单→处理记录→通知 | 投递失败与业务失败分别提示 |
| P-22 | 文档中心 | 接入 | 拟增 `docs` | 模型能力→SDK示例→版本和错误手册 | 密钥用占位符，标注适用环境 |
| P-23 | 公共状态页 | 公开 | 拟增 `/status` | 组件→事件→维护订阅 | 未知单独展示，禁止租户和内部节点信息 |
| P-24 | 审批中心 | 首页 | `approvals` | 待办→差异和影响→审批→执行结果 | 异人复核，冲突后更新证据重新送审 |
| P-25 | 网关配置中心 | 供给 | `routing` | 仿真→提交→复核→回读 | 过期基线失效，回退也需复核 |
| P-26 | 智能观测 | 治理 | `intelligence` | 四类信号→会话证据→建议→审批 | 样本不足不形成自动执行指令 |
| P-27 | 客户管理 | 组织 | `customer-management` | 组织→团队与成员→预算与用量→导出 | 开户受实名限制，关户先核对余额 |
| A01 | 网关资源 | 供给 | `gateway` | 端点清单→护栏、MCP、工具集、A2A、透传→回读 | 受信模板，未适配操作仅展示支持级别 |
| A02 | 路由策略 | 供给 | `routing` | 策略→候选与排除→回放→灰度→恢复 | 运行版漂移须核对，试算不发模型请求 |
| A03 | 请求诊断 | 观测 | `insights` | 请求→路由决策与尝试→产出与扣费→证据 | 未计量、未结算、数据过期分开 |
| A04 | 商品与套餐 | 供给 | `catalog`、`plans` | 模型或组合→权益与定价→订购、续退和下架 | 有效合同继续履约，版本变更不覆盖 |
| A05 | 客户组织 | 组织 | `customer-orgs`、`kyc`、`my/kyc` | 客户→实名→开户→合同与信用 | 未结订单阻断注销，实名材料分权 |
| A06 | 引擎客户实验 | 组织 | `downstream` | 应用令牌→组织、团队、成员→预算和费用 | 同名组织不合并，成员额度不产生第二份应收 |
| A07 | 内控与对账 | 资金 | `governance`、`cost-report` | 核对→差异→归属、分摊、账单、回执 | 未归属进队列，超差阻断过账 |
| A08 | 合规与留存 | 治理 | `compliance`、`governance` | 义务→签核→保全、证据与履行状态 | 销毁和保留结果只读，缺证据提示待复核 |
| A09 | Lens分析 | 观测 | `lens`、`lens-insights` | 会话→步骤→评测与提示词版本，组织→信号→护栏草案 | 沿用自建评测，组织入口受内控开关限制 |
| A10 | 经营分析 | 资金 | `redeem` | 经营损益→成本差异、兑换活动、赔付和开放平台 | 收入、赠送和探索成本分列，赔付经审批 |
| A11 | 隔离实验 | 运行 | `runtime` | 隔离检查→账号与网络状态→限额告警和审计 | 默认关闭，外部与白牌不可见 |
| A12 | 个人与站点 | 组织 | 拟增 `profile` | 身份→设备和会话，管理员另见品牌与模块状态 | 站点配置只读，切换身份域重新认证 |

## 业务流程

| 流程 | 场景 | 主责 | 相关视图 | 正常路径 | 异常处理 | 关联用例 |
| --- | --- | --- | --- | --- | --- | --- |
| F01 | 租户/客户入驻与开户 | 组织运营 | P-01、A05、P-10、P-27 | 申请、实名或目录校验、建组织、分配最小权限 | 冻结或材料不足不签发，重复开户复用申请 | TC-DEV-01、TC-ORG-01、TC-CUS-01 |
| F02 | API 密钥全生命周期 | 开发者 | P-05、P-06、P-27 | 用途、最小权限、一次展示、轮换或吊销 | 乱序回执不能恢复已吊销令牌，超时提示节点 | TC-DEV-03、TC-DEV-05、TC-DEV-06 |
| F03 | 模型渠道接入与上线（含验真准入） | 供给运营 | P-13、P-14、P-20、P-25 | 接入、端点与合同核验、合成试跑、验真、审批、灰度 | 失败保持旧部署，过期报告阻断上线 | TC-OPS-01、TC-OPS-05、TC-OPS-04 |
| F04 | 单次 API 调用全链路（主流程） | 开发者 | P-03、A03、P-08 | 鉴权、限额、预扣、选路、执行、计量、结算 | 首包前拒绝可解释，中断保留已产出，不盲重放 | TC-DEV-02、TC-DEV-04 |
| F05 | 智能路由与故障转移 | 值班运营 | A02、A03、P-19、P-25 | 候选、打分、执行、有限重试、回退与恢复 | 失败重验硬条件，半开失败重开，记录每次成本 | TC-OPS-03、TC-PTS-04 |
| F06 | 计量计费与账务扣费 | 财务 | P-08、A07、P-27 | 预扣、固价、按量结算、差额释放、逐笔核对 | 事件重复或迟到不重收，快照缺失挂待查 | TC-FIN-03、TC-PTS-01、TC-FIN-02、TC-FIN-05 |
| F07 | 充值与支付入账（对外运营） | 财务 | P-09、P-08 | 支付单、验签回调、到账、对账 | 掉单查原单，回调重复仍只有一笔入账 | TC-FIN-01 |
| F08 | 定价策略变更与灰度发布 | 定价运营 | P-15、P-16、P-24 | 草稿、回放、影响差异、双人审批、灰度、放量或恢复 | 版本冲突重审，回退失败冻结新发布 | TC-OPS-02、TC-PTS-06 |
| F09 | 用量预警与自动停服/恢复 | 组织管理员 | P-12、P-09、P-21、P-27 | 阶梯预警、硬拦截、调整与恢复 | 在途流式按预留结束，人工冻结独立保留 | TC-ORG-02、TC-FIN-06、TC-CUS-02 |
| F10 | 渠道对账与上游结算 | 财务 | A07、A10、P-21 | 账单导入、逐项核对、差异冻结、申诉、上游结算 | 正负差不相抵，缺成本不得出毛利结论 | TC-FIN-03、TC-OPS-06 |
| F11 | 安全事件处置（密钥泄露/攻击/内容违规） | 安全员 | P-17、P-05、P-18、P-26 | 事件、影响预览、遏制、调查、复核与恢复 | 误判可申诉，已吊销只能换发 | TC-SEC-01、TC-SEC-04、TC-ORG-04 |
| F12 | 故障告警与应急响应（平台自身） | 值班运营 | P-19、P-23、P-21、P-26 | 告警去重、定位、预案、通告、恢复与复盘 | 无权限预案转运维，未恢复不可关闭 | TC-OPS-03、TC-DEV-04、TC-LEN-01 |
| F13 | 模型持续抽检与验真仲裁 | 质量运营 | P-20、P-13、P-21 | 定期抽检、比对、隔离、仲裁、复测 | 版本变更重建基线，证据不足显示待判 | TC-OPS-05 |
| F14 | 内部预算分配与月度分摊（showback→chargeback） | 内控财务 | P-12、A07、P-24 | 预算、归属、展示、试分摊、复核、账单与回执 | 不明项隔离，超差冻结，历史更正追加记录 | TC-ORG-02、TC-ORG-03、TC-ORG-05、TC-FIN-04 |
| F15 | 日志回溯与数据导出取证 | 审计员 | P-18、P-24、A09、P-26 | 元数据定位、申请、复核、打包、受控下载 | 撤权立即拒绝，过期重审，下载全程有记录 | TC-SEC-02、TC-SEC-03、TC-SEC-05 |
| F16 | 用户权限变更与离职回收 | 组织管理员 | P-10、P-11、P-05 | 目录同步、回收会话和密钥、转交资产、复核 | 同名不同域互不影响，部分失败保留重试单 | TC-ORG-06、TC-SEC-06 |
| F17 | 点点充值与换算结算 | 财务 | P-09、P-16、P-08 | 支付批次、锁汇率、计点、核销、三账核对 | 跨汇率退款按原批次，尾差独列，异常挂账 | TC-PTS-01、TC-FIN-01 |
| F18 | Coding Plan 套餐购买、额度扣减与超套兜底 | 套餐运营 | A04、P-09、P-08 | 订购、额度桶扣减、超套、周期重置、升降退 | 重置失败不重复发放，余量不足按合同兜底 | TC-PTS-02 |
| F19 | 组合模型上架与计费 | 商品运营 | A04、A03、P-08 | 固化成员与产出条件、上架、执行、父单入账与成本拆分 | 部分失败按实际产出计收，上游已发生费用独记 | TC-PTS-03 |
| F20 | 成本感知路由决策与预算联动 | 路由运营 | A02、P-12、A03、P-25 | 成本快照、硬过滤、排序、预算联动、解释与回退 | 价格缺失不当零，预算恢复后撤回自动降档 | TC-PTS-04、TC-PTS-05、TC-PTS-06 |
| F21 | 订阅账号导入与验证绑定 | 实验管理员 | A11、P-18 | 授权复核、隔离登记、验证、绑定与状态检查 | 资质或授权不明保持关闭，凭据仅留隔离侧 | TC-SUB-01、TC-SUB-04 |
| F22 | 链式代理建立与出口验证 | 网络运维 | A11、P-19 | 审批证据、连通性核验、复检、健康结果与审计 | 未验或过期阻断，后台仅看证据 | TC-SUB-02 |
| F23 | 订阅调用与风控冷却 | 实验管理员 | A11、P-18 | 授权校验、限额、内部成本记录与异常暂停 | 风险或超限立即停用并复核，不转售、不切公开池 | TC-SUB-03、TC-SUB-04 |

## 验收用例

以下保留业务验收目标。浏览器场景、代理契约与白盒测试按行为拆分，不能据测试条数认定这些目标全部达成。高影响操作只读，实验用例限隔离域。

| 退出门 | 用例 | 主题 | 原优先级 | 关联流程 | 关联条目 | 验收要点 |
| --- | --- | --- | --- | --- | --- | --- |
| S1 | TC-DEV-01 | SSO 首登与角色落地 | P0 | F01 | IAM-02、IAM-03、IAM-07、POR-08 | 自动授开发者角色，落地开发者工作台，管理模块导航不可见，首调 checklist 展示 |
| S1 | TC-DEV-02 | 5 分钟首次成功调用 | P0 | F04 | KEY-01、KEY-02、GW-01、POR-03、POR-08、BIL-01 | 流式输出，计量条实时显示 token/费用/TTFT，checklist 三步全绿，日志可查到该调用且费用一致，全程 ≤5 分钟 |
| S1 | TC-DEV-04 | 告警到根因 ≤3 点击 | P0 | F04、F12 | GW-10、OBS-09、OPS-02 | ≤3 次点击到达单调用瀑布，错误三段式＋request_id 可复制，429 场景含 Retry-After |
| S1 | TC-DEV-06 | 泄露一键吊销 | P0 | F02 | KEY-05、9.3 | 影响面报告（近 7 天调用数/费用/在途请求）即时生成，全节点 ≤5s 拒绝，换发引导可用，全程留痕 |
| S1 | TC-ORG-01 | 四级组织与权限可见性 | P0 | F01 | IAM-01、IAM-03、IAM-06、9.1 | 导航按 9.1 矩阵裁剪，跨组织访问 API 返回 403 且前端不可见，前后端判定同源 |
| S1 | TC-ORG-02 | 预算硬拦截与分级预警 | P0 | F09、F14 | FIN-01、WAL-03、WAL-04 | 三级通知按级送达，超限新请求明确错误码拒绝，在途流式自然结束并计量，调额后 ≤5s 恢复 |
| S1 | TC-ORG-06 | 离职联动回收 | P0 | F16 | IAM-07、IAM-08、KEY-01 | 账号与关联 Key 自动冻结，权限复核报表含该记录，若冻结时仍有活跃调用触发 F11 排查 |
| S1 | TC-PTS-01 | 换算规则叠加与舍入 | P0 | F06、F17 | BIL-13、BIL-15、WAL-11 | 实扣点点与手算一致，舍入尾差入尾差科目，账单记录规则与汇率版本，三账对账平 |
| S1 | TC-PTS-04 | 成本路由选低本渠道 | P0 | F05、F20 | RT-12、RT-13 | 选中低成本渠道，低于质量底线渠道被排除，单调用瀑布展示成本快照＋命中规则＋得分 |
| S1 | TC-SEC-02 | 三层关联取证检索 | P0 | F15 | OBS-01、OBS-04、OBS-06 | 三层面包屑跳转正确，敏感字段脱敏，跨租户数据不可见，保存视图可复用 |
| S1 | TC-SEC-06 | 权限前后端一致性 | P0 | F16 | IAM-04、10.5 | 前端控件置灰＋tooltip，直调返回 403，无「按钮可见点了报错」，判定同源 |
| S2 | TC-FIN-01 | 充值掉单补单与幂等 | P0 | F07、F17 | WAL-02、BIL-10 | 主动查单自动补单到账，重复回调幂等不重复入账，日对账平 |
| S2 | TC-FIN-03 | 三方对账差异处理 | P0 | F06、F10 | BIL-10、F10、BIL-09 | 差异行高亮且分类可解释，可疑账目冻结，申诉工单自动生成并关联原始调用 |
| S2 | TC-FIN-06 | 后付费授信与逾期分级停服（首发新增） | P1 | F09 | WAL-09、WAL-03 | 授信开通/变更须双人审批，额度内调用正常，逾期按「预警→限制新增→停服」分级执行，还款后自动恢复，全程留痕 |
| S2 | TC-OPS-01 | 渠道准入门禁与双轨校验 | P0 | F03 | CH-04、CH-06、CH-07、VER-02 | 端点不匹配即时红字提示「将走按量计费」，未过验真「上线」置灰＋原因，四重测试通过后可灰度 |
| S2 | TC-OPS-02 | 定价灰度与回滚 | P1 | F08 | BIL-02、BIL-06、BIL-07 | diff 预览含受影响租户数与收入影响，仅灰度租户按新价计费，回滚 ≤5s 全节点生效，版本状态机正确 |
| S2 | TC-OPS-03 | 熔断转移与假恢复处置 | P0 | F05、F12 | RT-02、RT-03、CH-02、OPS-08 | 摘除 ≤10s，流量切至健康渠道，假恢复触发二次熔断＋人工工单，状态页与事件通知同步 |
| S2 | TC-PTS-02 | 套餐额度扣减与超套兜底 | P0 | F18 | WAL-12、BIL-13 | 额度扣减正确，兜底链逐级生效，重置幂等不重复计量，升级按剩余价值折算差价 |
| S2 | TC-PTS-03 | 组合模型分摊对账 | P1 | F19 | BIL-14、CH-12 | 对外扣统一点点价，对内按成员实际调用分摊，未产出阶段不扣点，差额入毛利科目且对账平 |
| S2 | TC-PTS-05 | 预算吃紧自动降档 | P1 | F20 | RT-13、FIN-01 | 权重自动移向成本/降级链生效，管理员收到通知，预算调整后恢复原档位，全程留痕 |
| S2 | TC-PTS-06 | 规则仿真与影子灰度 | P1 | F08、F20 | RT-13 | 回放输出成本/质量/时延三指标对比，影子期不影响生产响应，未放行不生效，回滚后旧规则恢复 |
| S2 | TC-SEC-01 | 内容策略仿真门禁 | P1 | F11 | SEC-09、SEC-04 | 未仿真不可生效，仿真报告含误杀样本预览，生效后命中记录与调用日志关联 |
| S2 | TC-SEC-03 | 取证导出审批与留痕 | P0 | F15 | OBS-06、F15 | 无审批不可导出，包带 manifest 校验＋AES-256＋租户隔离，导出行为本身入审计 |
| S2 | TC-SEC-04 | 安全事件一键遏制 | P0 | F11 | KEY-05、SEC-04、F11 | 遏制动作一键化，影响面报告即时生成，处置全程留痕，按级别通知相关方 |
| S2 | TC-SEC-05 | 合规台账与留存举证 | P0 | F15 | SEC-06、SEC-08、OBS-05 | 按留存策略核验可查窗口、到期拦截、异人复核与作业证据。后台无销毁入口，写入拒绝 |
| S3 | TC-DEV-03 | 测试/生产环境隔离 | P1 | F02 | KEY-07、WAL-04 | test 被硬拦截（明确错误码），prod 不受影响，环境徽标与账单分列正确 |
| S3 | TC-DEV-05 | 双 Key 平滑轮换 | P1 | F02 | KEY-04、IAM-08 | 宽限期内新旧均可用，到期旧 Key 全节点 ≤5s 拒绝，新 Key 正常，审计含轮换记录 |
| S3 | TC-FIN-02 | 账单订阅与自助导出 | P1 | F06 | BIL-04、BIL-12、WAL-05 | 账单按期自动推送，导出异步进度＋完成通知＋7 天有效链接，发票与账单勾稽一致 |
| S3 | TC-FIN-04 | 归属隔离与结算门槛 | P1 | F14 | FIN-02、FIN-04 | 未归属流量入隔离队列不入账，归属置信度报表可见，对账误差 ≥0.5% 时结算被阻断 |
| S3 | TC-FIN-05 | 争议调账双人复核 | P1 | F06 | BIL-09 | 单人无法完成调账，调账原因留痕，账单版本化更新并通知客户 |
| S3 | TC-OPS-04 | 上游余额预警与调价提案 | P1 | F03 | CH-10、CH-11 | 余额告警＋渠道权重下调，调价自动生成定价提案进入 F08 审批，不直接改价 |
| S3 | TC-OPS-05 | 抽检失败处置与恢复 | P1 | F03、F13 | VER-03、VER-05、VER-07 | 抽检失败自动暂停路由＋仲裁工单，恢复须重过准入测试，上游版本变更触发基线重建 |
| S3 | TC-OPS-06 | 渠道级损益核算 | P1 | F10 | OPE-05、BIL-05 | 毛利＝收入−上游成本−分摊，与对账报表一致，套餐/按量口径分列不混算 |
| S3 | TC-ORG-03 | 预算调整审批闭环 | P1 | F14 | FIN-07、POR-05 | 待办徽标＋diff 预览，批准后 ≤5s 生效留痕，驳回必填理由且申请人即时通知 |
| S3 | TC-ORG-04 | 安全策略仿真与回滚 | P1 | F11 | SEC-09、IAM-04 | 仿真报告展示历史命中样本数，未仿真不可直接生效，回滚后旧策略恢复，版本历史可查 |
| S3 | TC-ORG-05 | 成本周报与数字下钻 | P1 | F14 | FIN-03、BIL-05、BIL-11、BIL-12 | 周报自动送达（六要素齐全），金额 ≤3 层下钻到逐笔调用，口径 tooltip 含舍入/缓存规则 |
| E | TC-SUB-01 | 账号导入验证绑定 | P2 | F21 | SUB-01、SUB-02、PRX-02、PRX-03 | 仅授权主体可登记隔离账号，未验证不得使用 |
| E | TC-SUB-02 | 出口验证与复检 | P2 | F22 | PRX-01、PRX-02、PRX-05 | 授权网络验证、证据留存和到期复检，运维变更只读 |
| E | TC-SUB-03 | 风控冷却与轮换 | P2 | F23 | SUB-03、SUB-04、SUB-05 | 配额或风险异常暂停，人工复核后方可恢复 |
| E | TC-SUB-04 | 隔离与许可审计 | P2 | F21、F23 | SUB-02、PRX-05、SEC-08 | 外部访问拒绝，网络、账务和凭证隔离，许可与审计可查 |
| S2 | TC-CUS-01 | 客户层级与归因（无 5/5/5 限制） | P1 | F01、F02、F04 | CUS-01、CUS-02 | 第六个组织、团队、成员可创建。别名、双前缀、未归因隔离、错配拒绝 |
| S2 | TC-CUS-02 | 客户预算与 webhook | P1 | F06、F09 | CUS-03、CUS-04 | 并发预扣与周期重置、回执签名和幂等重试、版本化导出 |
| S2 | TC-LEN-01 | 信号到策略闭环 | P1 | F11、F12、F15 | OBS-11、OBS-12、SEC-10 | 注入异常、审批前不生效、异人复核、版本与回滚 |

## 业务子项

| 业务号 | 业务子项 | 归属域 | 对应功能 |
| --- | --- | --- | --- |
| D01-1 | OpenAI 兼容统一 API | 统一接入与协议 | GW-01、GW-09、GW-10、GW-11 |
| D01-2 | 多协议入口 | 统一接入与协议 | GW-02、GW-07、GW-14 |
| D01-3 | 上游协议转换 | 统一接入与协议 | GW-03、GW-09、GW-12 |
| D01-4 | 接口注册与版本管理 | 统一接入与协议 | GW-06 |
| D01-5 | 多端接入适配 | 统一接入与协议 | GW-07、GW-15 |
| D01-6 | 流式与长连接治理 | 统一接入与协议 | GW-04 |
| D01-7 | 模型别名与映射 | 统一接入与协议 | GW-05 |
| D01-8 | 多模态能力接入 | 统一接入与协议 | GW-08、GW-13 |
| D01-9 | 网关运行配置管理 | 统一接入与协议 | GW-16 |
| D02-1 | 渠道配置管理 | 模型与渠道 | CH-01、CH-06、CH-13 |
| D02-2 | 模型目录管理 | 模型与渠道 | CH-03 |
| D02-3 | 渠道健康与状态监控 | 模型与渠道 | CH-02 |
| D02-4 | 按量/套餐双轨渠道 | 模型与渠道 | CH-04、CH-10 |
| D02-5 | 上游凭证与合同管理 | 模型与渠道 | CH-05、CH-11 |
| D02-6 | 自托管模型接入 | 模型与渠道 | CH-09 |
| D02-7 | 渠道准入与验真联动 | 模型与渠道 | CH-06、CH-07 |
| D02-8 | 模型版本与上下架 | 模型与渠道 | CH-08 |
| D02-9 | 上架 SKU 管理 | 模型与渠道 | CH-12 |
| D03-1 | 多策略智能路由 | 路由与韧性 | RT-01、RT-15 |
| D03-2 | 负载均衡与多链路冗余 | 路由与韧性 | RT-01 |
| D03-3 | 熔断/降级/限流 | 路由与韧性 | RT-02、RT-04、RT-05、RT-10 |
| D03-4 | 失败重试与故障转移 | 路由与韧性 | RT-03、RT-11 |
| D03-5 | 成本/质量路由档位 | 路由与韧性 | RT-06 |
| D03-6 | 语义缓存与请求合并 | 路由与韧性 | RT-09 |
| D03-7 | 亲和性与一致性路由 | 路由与韧性 | RT-07、RT-08 |
| D03-8 | 成本感知路由 | 路由与韧性 | RT-12 |
| D03-9 | 复杂路由规则 | 路由与韧性 | RT-13 |
| D03-10 | 质量-成本优化 | 路由与韧性 | RT-14 |
| D04-1 | 多租户体系 | 身份、租户与权限 | IAM-01 |
| D04-2 | 统一身份认证与 SSO | 身份、租户与权限 | IAM-02、IAM-10 |
| D04-3 | RBAC+ABAC 双重权限 | 身份、租户与权限 | IAM-03、IAM-04 |
| D04-4 | 用户管理 | 身份、租户与权限 | IAM-05 |
| D04-5 | 个人资料中心 | 身份、租户与权限 | IAM-05、IAM-09 |
| D04-6 | 团队/项目层级 | 身份、租户与权限 | IAM-06 |
| D04-7 | 实名与准入 | 身份、租户与权限 | IAM-07 |
| D04-8 | 权限变更审计 | 身份、租户与权限 | IAM-08 |
| D05-1 | 密钥全生命周期 | 密钥与凭证 | KEY-01、KEY-04 |
| D05-2 | 密钥级授权与限额 | 密钥与凭证 | KEY-02、KEY-07、KEY-08 |
| D05-3 | 密钥状态监控 | 密钥与凭证 | KEY-03 |
| D05-4 | 上游凭证保险箱 | 密钥与凭证 | CH-05 |
| D05-5 | 泄露检测与自动处置 | 密钥与凭证 | KEY-05 |
| D05-6 | 临时凭证与 STS | 密钥与凭证 | KEY-06 |
| D06-1 | 多维计量 | 计量计费与定价 | BIL-01 |
| D06-2 | 定价引擎 | 计量计费与定价 | BIL-02、BIL-11 |
| D06-3 | 实时账单与明细 | 计量计费与定价 | BIL-03、BIL-04、BIL-10、BIL-12 |
| D06-4 | 成本分摊分析 | 计量计费与定价 | BIL-05、BIL-16 |
| D06-5 | 定价策略灰度发布 | 计量计费与定价 | BIL-06 |
| D06-6 | 成本收益实时监控 | 计量计费与定价 | BIL-07 |
| D06-7 | 缓存/峰谷/阶梯计价 | 计量计费与定价 | BIL-08 |
| D06-8 | 内部成本价体系 | 计量计费与定价 | BIL-01、BIL-07 |
| D06-9 | 计量争议与调账 | 计量计费与定价 | BIL-09、BIL-10 |
| D06-10 | 点点换算规则 | 计量计费与定价 | BIL-13、BIL-15 |
| D06-11 | 组合模型计费 | 计量计费与定价 | BIL-14 |
| D07-1 | 实时余额与充值 | 钱包与交易 | WAL-01、WAL-02、WAL-09、WAL-10 |
| D07-2 | 用量预警与自动停服 | 钱包与交易 | WAL-03、WAL-04 |
| D07-3 | 账务双流水 | 钱包与交易 | BIL-03、WAL-01、WAL-04 |
| D07-4 | 支付安全 | 钱包与交易 | WAL-02 |
| D07-5 | 发票与财务对接 | 钱包与交易 | WAL-05 |
| D07-6 | 退款与争议处理 | 钱包与交易 | WAL-06 |
| D07-7 | 兑换码/赠送额度 | 钱包与交易 | WAL-07 |
| D07-8 | 订阅套餐 | 钱包与交易 | WAL-08 |
| D07-9 | 点点账户 | 钱包与交易 | WAL-11 |
| D07-10 | 套餐 SKU | 钱包与交易 | WAL-12 |
| D07-11 | 客户三级管理 | 钱包与交易 | CUS-01、CUS-02、CUS-03、CUS-04 |
| D08-1 | 精细化速率限制 | 安全与合规 | SEC-01 |
| D08-2 | 多维访问管控 | 安全与合规 | SEC-02、SEC-09 |
| D08-3 | 数据加密与脱敏 | 安全与合规 | SEC-03 |
| D08-4 | 内容安全审核 | 安全与合规 | SEC-04、SEC-10 |
| D08-5 | Prompt 注入与数据防泄漏 | 安全与合规 | SEC-05 |
| D08-6 | 合规义务管理 | 安全与合规 | SEC-06 |
| D08-7 | 攻击防护 | 安全与合规 | SEC-07 |
| D08-8 | 安全标准对齐 | 安全与合规 | SEC-08 |
| D09-1 | 全链路调用日志 | 观测与审计 | OBS-01 |
| D09-2 | 指标数据看板 | 观测与审计 | OBS-02 |
| D09-3 | 操作审计 | 观测与审计 | OBS-03 |
| D09-4 | 分布式追踪 | 观测与审计 | OBS-04、OBS-09 |
| D09-5 | 数据留存与生命周期 | 观测与审计 | OBS-05、OBS-08、OBS-10 |
| D09-6 | 回放与取证导出 | 观测与审计 | OBS-06 |
| D09-7 | 质量观测 | 观测与审计 | OBS-07 |
| D09-8 | 智能观测与策略闭环 | 观测与审计 | OBS-11、OBS-12 |
| D10-1 | 失败行为追踪 | 运行与高可用 | OPS-01 |
| D10-2 | 告警阈值配置 | 运行与高可用 | OPS-02、OPS-08 |
| D10-3 | 自动化诊断 | 运行与高可用 | OPS-03 |
| D10-4 | 多活容灾 | 运行与高可用 | OPS-04 |
| D10-5 | 弹性伸缩 | 运行与高可用 | OPS-05 |
| D10-6 | 变更与发布管理 | 运行与高可用 | OPS-06 |
| D10-7 | 备份与演练 | 运行与高可用 | OPS-07 |
| D11-1 | Portal 门户首页 | 门户与自助 | POR-01 |
| D11-2 | 概览仪表盘 | 门户与自助 | POR-02 |
| D11-3 | 开发者自助 | 门户与自助 | POR-03、POR-04、POR-08 |
| D11-4 | 管理控制台 | 门户与自助 | IAM-03、POR-07 |
| D11-5 | 自助服务流程 | 门户与自助 | POR-05 |
| D11-6 | 消息与公告 | 门户与自助 | POR-06 |
| D11-7 | 统一管理后台 | 门户与自助 | POR-09 |
| D12-1 | 团队配额与预算 | 内控与 FinOps | FIN-01、FIN-07 |
| D12-2 | 成本归属治理 | 内控与 FinOps | FIN-02 |
| D12-3 | Showback 成本展示 | 内控与 FinOps | FIN-03 |
| D12-4 | Chargeback 内部结算 | 内控与 FinOps | FIN-04 |
| D12-5 | 共享成本分摊 | 内控与 FinOps | FIN-05 |
| D12-6 | 用量治理与优化 | 内控与 FinOps | FIN-06 |
| D13-1 | 入库认证 | 模型验真 | VER-01、VER-02、VER-07 |
| D13-2 | 持续抽检 | 模型验真 | VER-01、VER-03 |
| D13-3 | 混入检测 | 模型验真 | VER-04 |
| D13-4 | 验真公示与报告 | 模型验真 | VER-06 |
| D13-5 | 争议仲裁与熔断联动 | 模型验真 | VER-05 |
| D14-1 | 客户与商机管理 | 运营与生态 | OPE-01 |
| D14-2 | 营销与增长 | 运营与生态 | OPE-02 |
| D14-3 | 工单与支持 | 运营与生态 | OPE-03、OPE-06 |
| D14-4 | 开放平台 | 运营与生态 | OPE-04 |
| D14-5 | 经营分析 | 运营与生态 | OPE-05 |
| D14-6 | 套餐运营 | 运营与生态 | OPE-07 |
| D15-1 | 订阅账号池管理 | 隔离订阅实验 | SUB-01、SUB-02 |
| D15-2 | 链式代理与出口验证 | 隔离订阅实验 | PRX-01、PRX-02、PRX-03、PRX-04、PRX-05 |
| D15-3 | 订阅渠道路由与内部成本 | 隔离订阅实验 | SUB-03、SUB-04、SUB-05 |

## 高频操作

保留附件第 9.2 节预算作为目标。以默认工作台或授权通知为起点，记录真实点击和键盘操作，文本输入单列。对强制安全确认另记录完整步数，超过预算时优化入口，保留确认。区分申请提交、异步结束与另一位审批人的操作。

| 任务 | 角色 | 起点 | 目标交互次数 | 完成反馈 |
| --- | --- | --- | --- | --- |
| 首次成功调用 | 开发者 | 首页 checklist | ≤6 | 流式输出＋费用跳动＋checklist 变绿 |
| 创建 API Key | 开发者 | ⌘K/密钥页 | ≤4 | secret 仅展示一次＋已保存确认 |
| 充值 | 组织管理员/财务 | 余额卡片 | ≤3 | 余额实时刷新，停服账户自动恢复提示 |
| 排查失败调用 | 开发者/运维 | 告警通知深链 | ≤3 | 错误三段式＋request_id 一键复制 |
| 调整团队预算 | 组织管理员 | 预算页 | ≤3 | diff 预览＋生效倒计时（≤5s） |
| 接入新渠道 | 平台管理员 | 渠道页 | ≤5 | 测试结果内联，未过验真置灰「上线」 |
| 调价 | 平台管理员 | 定价页 | ≤5 | 收入影响预估＋灰度范围预览 |
| 处置密钥泄露 | 安全/开发者 | 告警深链 | ≤3 | 影响面报告（调用数/费用）即时生成 |
| 导出月账单 | 财务 | 账单中心 | ≤2 | 异步任务进度＋完成通知 |
| 内容拦截申诉 | 开发者 | 日志详情 | ≤3 | 工单号＋SLA 倒计时 |
| 权限复核 | 审计员 | 审计页 | ≤2 | 报表含「谁能用何模型花谁的钱」 |
| 审批处理 | 各管理员 | 待办徽标 | ≤3 | 申请人即时通知＋留痕 |
