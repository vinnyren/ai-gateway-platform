# 枢衡 v1.9 逐项核对

链接旁列出可查看说明的演示账号。demo 从客户入口登录，其余从员工入口登录。用例列定位同域浏览器场景，不能证明该行所有分支均已通过。原清单保留流程、验收用例和代码锚点。

[可筛选清单](shuheng-items.html) · [测试结论](shuheng-completion.md) · [原清单](../proposals/shuheng-v1.9/matrix.md)

| 优先级 | 总计 | 本地 | 部分 | 兼容 | 沙箱 | 外验 | 隔离 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P0 | 59 | 29 | 22 | 5 | 2 | 1 | 0 |
| P1 | 78 | 18 | 48 | 5 | 5 | 2 | 0 |
| P2 | 27 | 5 | 9 | 0 | 3 | 0 | 10 |
| 合计 | 164 | 52 | 79 | 10 | 10 | 3 | 10 |

- 本地　已有本地业务路径，按说明范围核验
- 部分　有入口或部分逻辑，仍缺具体行为
- 兼容　已有接入路径，需要供应商或身份源联试
- 沙箱　模拟资金或模拟外部依赖
- 外验　依赖真实集群、故障域或恢复演练
- 隔离　仅内部实验边界，未开放生产能力

| 编号 | 功能 | 优先级 | 边界 | 本机入口 | 操作和待补内容 | 同域场景 |
| --- | --- | --- | --- | --- | --- | --- |
| GW-01 | OpenAI 兼容接口 | P0 | 兼容 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 转发对话、向量及重排，按接口目录检查模型能力。实际 SDK 版本须逐项联调。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-02 | Anthropic 兼容接口 | P0 | 兼容 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 消息模式核对工具事件和用量。不同提供商的流式停止原因需实测。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-03 | 协议转换引擎 | P0 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 按模型协议选择已有适配器。没有可编辑的任意协议映射器。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-04 | 流式转发 | P0 | 部分 | [/admin/insights](http://localhost:8890/admin/insights) · `admin` | 查看请求耗时、流式响应和异常。各厂商断流后的产出结算待验证。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-05 | 模型别名服务 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 配置虚拟模型及目标，仿真后复核发布，核对回读和回退版本。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-06 | 接口版本管理 | P1 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 使用已登记的版本路径并查看请求版本。缺少版本退役计划和迁移通知。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-07 | 管理 OpenAPI/gRPC | P1 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 管理接口提供 OpenAPI，独立 gRPC 服务尚未实现。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-08 | 多模态接口族 | P1 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 大小模型、向量和重排分别设置上限。图片、音频、视频全链路计费未齐。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-09 | 请求规范化 | P0 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 请求会检查模型参数和上下文。部分第三方扩展字段没有独立规则。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-10 | 统一错误码与响应头规范 | P0 | 部分 | [/admin/insights](http://localhost:8890/admin/insights) · `admin` | 按请求号查状态、限流与重试。部分原生端点仍依赖提供商响应头。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-11 | 请求幂等 | P1 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 同一范围内相同幂等键重复提交会拒绝，暂不回送首次成功响应。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-12 | 结构化输出与工具调用一致性 | P1 | 兼容 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 按渠道试跑结构化输出和工具调用，需补实际提供商协议矩阵。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-13 | 批量与异步任务 | P2 | 部分 | [/admin/my/overview](http://localhost:8890/admin/my/overview) · `demo` | 上传小批文本，可取消并下载逐行结果。关闭页面后不在后台续跑。 | [batch](../../apps/portal_web/e2e/batch.e2e.ts) |
| GW-14 | 三路径接入 | P1 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 查看兼容入口、原生路径与受控透传的能力差异。未验全部上游。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-15 | MCP/Agent 网关接入 | P2 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 管理已授权的工具和代理资源，复杂编排与外部工具执行待联调。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-16 | 网关运行配置后台 | P1 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 按资源类型填写参数、预检与发布。仅支持已适配的运行参数。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| CH-01 | 渠道 CRUD 与启停 | P0 | 本地 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 按模型创建渠道，填写端点、密钥和权重。启停后检查投影结果再归档。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| CH-02 | 渠道健康探测 | P0 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 真实用量和主动试跑分开查看。反复假恢复后的自动工单仍缺。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| CH-03 | 模型目录 | P0 | 本地 | [/admin/catalog](http://localhost:8890/admin/catalog) · `admin` | 从渠道与价目中选择候选模型。核对能力、上下文、输出上限与接入文档。向量模型用文本输入和向量输出，重排模型需增加文档列表并输出评分。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) |
| CH-04 | 双轨凭据建档 | P1 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 分开建按量和订阅端点，使用对应凭证。尚未覆盖全部厂商防误配检查。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| CH-05 | 上游凭证管理 | P0 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 只写入新凭证，检查轮换、到期和回读。合同折扣到期联动不完整。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| CH-06 | 渠道测试台 | P0 | 兼容 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 绑定连接后选版本试跑，核对耗时、计量与协议。外部调用需独立验证。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| CH-07 | 验真准入卡点 | P1 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 对话商品要求有效正式验真。旧存量渠道与非对话类型覆盖范围不同。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| CH-08 | 模型上下架流程 | P1 | 本地 | [/admin/catalog](http://localhost:8890/admin/catalog) · `admin` | 填写版本、授权单编号、变更和公告。通过检查后提交，另一位运营人员在待复核中发布。目录灰度只影响展示，流量比例请在渠道页设置。下架前填写迁移方案。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) |
| CH-09 | 自托管渠道纳管 | P1 | 兼容 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 自托管端点按兼容协议建档，需对实际推理服务回归。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| CH-10 | 上游余额/配额同步 | P1 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 查看连接、配额池和余量。厂商实时余额采集适配器待补。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| CH-11 | 上游价格同步 | P1 | 部分 | [/admin/price-books](http://localhost:8890/admin/price-books) · `admin` | 按行填写厂商报价，比较差异并下载报告。尚未定时抓取官方报价。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| CH-12 | 上架 SKU 管理 | P1 | 部分 | [/admin/catalog](http://localhost:8890/admin/catalog) · `admin` | 组合至少选两个成员，需单独部署组合别名和按次价。套餐须匹配授权模型与额度。发布前核对七天内的试跑、当前价目与回读。自动编排与存量价值迁移未齐。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) |
| CH-13 | 提供商日预算与动态限流 | P1 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 设置部署预算、并发和限流，检查拒绝原因。自适应调速待补。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| RT-01 | 路由策略引擎 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 按业务目标配置选路，先仿真，审批后检查生效版本。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-02 | 熔断器 | P0 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 设置失败阈值与冷却，查看尝试轨迹。缺少多实例半开过程的完整可视化。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-03 | 重试与 failover | P0 | 部分 | [/admin/insights](http://localhost:8890/admin/insights) · `admin` | 查逐次尝试、失败原因及耗时，跨厂商重试边界待验证。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-04 | 降级链 | P0 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 设置降级目标并核对环路。按实际产出阶段拆账待补。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-05 | 入口限流 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 按租户、令牌、模型及来源设置速率，检查限流与部署预算拒绝。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-06 | 路由档位与标签路由 | P1 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 用分组和模型选择限定候选，业务标签组合未完全覆盖。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-07 | 会话亲和 | P1 | 兼容 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 使用现有路由策略的亲和能力。需验证跨实例会话切换。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-08 | 灰度分流 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 从测试组逐步放量，按阶段回读。此处控制真实流量，目录展示另设。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-09 | 语义缓存 | P2 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 可管理缓存策略，独立语义库、相似度评测和计价未闭环。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-10 | 排队与削峰 | P1 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 设置有限等待与并发限制，持久优先队列待补。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-11 | 超时预算编排 | P1 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 设置超时并查看逐次用时。各协议分阶段超时尚未全部开放。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-12 | 成本感知路由 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 按质量门槛过滤候选，比较预估成本与失败重试影响，可查选路依据。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-13 | 复杂路由规则引擎 | P1 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 按模型、输入量和项目预算配置优先规则，零比例供影子观察。历史回放有限。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-14 | 质量-成本联合优化 | P2 | 部分 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 质量门槛与重试成本共同筛选，尚未实现自动探索和策略提升。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-15 | 路由分组与虚拟模型 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 选择分组和别名目标，预览生效配置后复核发布。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| IAM-01 | 租户体系 | P0 | 部分 | [/admin/customer-management](http://localhost:8890/admin/customer-management) · `admin` | 按组织分域管理成员和预算。跨缓存、导出和任务全维度隔离待持续验证。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-02 | 认证中心 | P0 | 兼容 | [/admin/system/accounts](http://localhost:8890/admin/system/accounts) · `admin` | 使用员工和客户身份域，核查会话，外部多因素及联合登录取决于身份源。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-03 | RBAC 角色模型 | P0 | 本地 | [/admin/system/roles](http://localhost:8890/admin/system/roles) · `admin` | 检查角色功能点与资源范围，登录后按授权显示菜单和操作。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-04 | ABAC 策略引擎 | P0 | 部分 | [/admin/key-policies](http://localhost:8890/admin/key-policies) · `admin` | 部门与渠道范围可配置，时间、来源和地域约束分布在令牌及网关，地域需部署映射。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-05 | 用户管理界面 | P0 | 本地 | [/admin/my/members](http://localhost:8890/admin/my/members) · `demo` | 按角色或状态筛选成员，核对月用量和令牌限额。批量停用后可只重试仍勾选的失败成员。 | [detail-controls](../../apps/portal_web/e2e/detail-controls.e2e.ts) |
| IAM-06 | 组织层级 | P1 | 部分 | [/admin/departments](http://localhost:8890/admin/departments) · `admin` | 管理部门、项目及人员归属，多层组织继承尚未完整实现。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-07 | 实名与目录同步 | P0 | 部分 | [/admin/kyc](http://localhost:8890/admin/kyc) · `admin` | 人工审核实名资料，在员工页核查目录同步。外部实名服务和增量同步待验。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-08 | 权限审计与复核 | P0 | 本地 | [/admin/system/roles](http://localhost:8890/admin/system/roles) · `admin` | 查看角色和授权复核，导出权限快照，对照令牌范围和审计记录。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-09 | 会话与设备管理 | P1 | 部分 | [/admin/system/accounts](http://localhost:8890/admin/system/accounts) · `admin` | 在顶部设备入口核对登录设备和会话，外部身份源全局登出待验。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-10 | JWT 认证与 break-glass | P1 | 兼容 | [/admin/system/accounts](http://localhost:8890/admin/system/accounts) · `admin` | 配置受控应急授权并由第二人复核。备用身份源默认关闭。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-01 | Key 生命周期 | P0 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) · `demo` | 签发后仅显示一次原文，查看有效期与范围，可停用、恢复或吊销。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-02 | Key 级策略 | P0 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) · `demo` | 按模型、来源、调用端点、时间、预算和速率设置令牌限制。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-03 | Key 监控告警 | P0 | 部分 | [/admin/my/usage](http://localhost:8890/admin/my/usage) · `demo` | 选择令牌查看消耗和明细，单钥分级告警和送达核验待补。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-04 | 双 Key 平滑轮换 | P1 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) · `demo` | 发起轮换，检查新令牌并行期和旧令牌回收，不复制原文到工单。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-05 | 泄露应急处置 | P1 | 部分 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) · `demo` | 紧急停用并核查影响。全节点传播时延和泄露调查自动化待验。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-06 | 临时凭证 | P2 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) · `demo` | 为短期任务限定模型和有效期，过期后检查回收状态。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-07 | 密钥环境与分组 | P1 | 部分 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) · `demo` | 可按环境分组，组织余额仍共享，独立环境资金池待补。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-08 | 密钥策略钩子与命名规范 | P1 | 本地 | [/admin/key-policies](http://localhost:8890/admin/key-policies) · `admin` | 设置名称和可选模型范围，签发时校验并保留操作记录。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| BIL-01 | 逐调用计量 | P0 | 本地 | [/admin/my/usage](http://localhost:8890/admin/my/usage) · `demo` | 按请求查输入输出、缓存、渠道、计量来源、成功状态和价目版本。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-02 | 计价公式引擎 | P0 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books) · `admin` | 逐行设置成本、倍率、阶梯、专属价与计费规则，用样例试算后提交复核。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-03 | 计费流水 | P0 | 本地 | [/admin/statements](http://localhost:8890/admin/statements) · `admin` | 按结算键关联调用和复式分录，用日对账核查缺失、差额与重复影响。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-04 | 账单与导出 | P0 | 本地 | [/admin/my/billing](http://localhost:8890/admin/my/billing) · `demo` | 查看月结单与逐笔明细，申请后台 Excel，收到通知后在有效期内下载。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| BIL-05 | 成本分摊引擎 | P0 | 本地 | [/admin/governance](http://localhost:8890/admin/governance) · `admin` | 按部门、项目和渠道核对成本。平台运营费按均摊、基点或用量单列。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| BIL-06 | 定价灰度与回滚 | P1 | 部分 | [/admin/price-books](http://localhost:8890/admin/price-books) · `admin` | 价目草稿复核后发布，可用旧版本试算。按租户灰度与自动回退待补。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-07 | 成本收益看板 | P1 | 部分 | [/admin/overview](http://localhost:8890/admin/overview) · `admin` | 已知成本与缺报分列，完整渠道损益及分摊后毛利待补。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-08 | 缓存/峰谷/套餐计价 | P1 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books) · `admin` | 设置缓存读写价、输入阶梯和条件倍率。套餐额度另在套餐页维护。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-09 | 调账工作台 | P1 | 本地 | [/admin/customer-orgs](http://localhost:8890/admin/customer-orgs) · `admin` | 核实账单和凭证后申请调账，由另一人复核并检查余额记录。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-10 | 每日对账 | P0 | 本地 | [/admin/statements](http://localhost:8890/admin/statements) · `admin` | 每天核对调用和分录，差异按组织挂起出账，修正后在运行中心重试。 | [closing](../../apps/portal_web/e2e/closing.e2e.ts) |
| BIL-11 | 计费规则规范 | P0 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books) · `admin` | 按价目版本配置币种、失败计费和舍入，零价与缺价分开核对。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-12 | 账单订阅与预算预测 | P1 | 部分 | [/admin/my/billing](http://localhost:8890/admin/my/billing) · `demo` | 可选日周月站内摘要，查看七天和三十天预测。外部邮件订阅未联接。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| BIL-13 | 计费↔点点换算规则引擎 | P0 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books) · `admin` | 按时段、模型和客户组试算点数，查看费率版本、实算和舍入尾差。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-14 | 组合模型计费 | P1 | 部分 | [/admin/catalog](http://localhost:8890/admin/catalog) · `admin` | 组合要求统一按次售价和成员证据。未实现逐阶段成本归集、降级分摊和独立毛利科目。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) |
| BIL-15 | 点点价目与汇率管理 | P0 | 部分 | [/admin/price-books](http://localhost:8890/admin/price-books) · `admin` | 费率版本与价目联动，提供历史回放和原批次退款。独立汇率灰度待补。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-16 | tag 预算与程序化 spend 报告 | P1 | 部分 | [/admin/customer-management](http://localhost:8890/admin/customer-management) · `admin` | 管理可信标签预算，查看和导出费用。通用编程报表过滤条件待扩展。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| CUS-01 | 客户三级模型 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management) · `admin` | 按组织、团队和成员维护归属，核对管理员、成员状态及预算版本。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| CUS-02 | 客户归因口径 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management) · `admin` | 设置可信归因和强制校验，按标签筛选，导出时避免跨标签重复合计。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| CUS-03 | 客户预算与通知 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management) · `admin` | 调整组织及成员预算，按阈值检查通知记录和预算变更历史。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| CUS-04 | 客户管理配置台 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management) · `admin` | 同一入口管理门户客户、版本与用量，独立引擎客户在实验页按权限访问。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| WAL-01 | 余额账户 | P0 | 本地 | [/admin/my/billing](http://localhost:8890/admin/my/billing) · `demo` | 区分实付、赠送、已用和可用，结合订单与消费明细核查余额。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-02 | 充值支付 | P0 | 沙箱 | [/admin/payments](http://localhost:8890/admin/payments) · `admin` | 在线支付使用沙箱，对公转账按凭证复核，未产生真实交易。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-03 | 预警与停服 | P0 | 部分 | [/admin/customer-orgs](http://localhost:8890/admin/customer-orgs) · `admin` | 检查低额和欠费状态，结清后核实恢复。全通道提醒送达需联调。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-04 | 预扣与硬拦截 | P0 | 部分 | [/admin/customer-orgs](http://localhost:8890/admin/customer-orgs) · `admin` | 现金预扣和额度拦截已有验证，点点与多层预算的统一预占尚缺。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-05 | 发票管理 | P1 | 沙箱 | [/admin/payments](http://localhost:8890/admin/payments) · `admin` | 由已出月结单申请，登记发票、红冲与重开，未连接税控系统。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| WAL-06 | 退款流程 | P1 | 沙箱 | [/admin/refunds](http://localhost:8890/admin/refunds) · `admin` | 按原订单与余额核查退款上限，申请后复核，真实退款未执行。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-07 | 兑换码系统 | P2 | 本地 | [/admin/redeem](http://localhost:8890/admin/redeem) · `admin` | 按批次设置金额、有效期和资金属性，复核后兑换，核对剩余数量。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-08 | 订阅套餐 | P2 | 沙箱 | [/admin/plans](http://localhost:8890/admin/plans) · `admin` | 在售、续订和退订按套餐分别管理。点数套餐在本地试运行。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| WAL-09 | 企业授信与后付费 | P1 | 本地 | [/admin/statements](http://localhost:8890/admin/statements) · `admin` | 复核授信和付款期限，核销回款、处理逾期，按月查出账结果。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-10 | 自动充值 | P2 | 沙箱 | [/admin/my/billing](http://localhost:8890/admin/my/billing) · `demo` | 客户管理员设置低余额阈值、单次补充和日上限。保存和对账时试运行，无银行卡扣款。 | [point-wallet](../../apps/portal_web/e2e/point-wallet.e2e.ts) |
| WAL-11 | 点点账户 | P0 | 沙箱 | [/admin/price-books](http://localhost:8890/admin/price-books) · `admin` | 付费和赠送批次分列，支持有效期、退款与对账。生产预占尚未接入。 | [point-wallet](../../apps/portal_web/e2e/point-wallet.e2e.ts) |
| WAL-12 | 套餐 SKU 与额度池 | P0 | 部分 | [/admin/plans](http://localhost:8890/admin/plans) · `admin` | 次数、Token 和点数额度可配置。并发、补包、现金和点数的统一兜底策略尚未打通。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| SEC-01 | 速率限制配置台 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing) · `admin` | 仿真和复核限流规则，结合网关拒绝记录核实范围、速率和并发。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-02 | 访问管控策略 | P0 | 部分 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) · `demo` | 配置来源、时段和接口边界。地域限制还需要部署侧网段映射。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-03 | 加密与脱敏 | P0 | 本地 | [/admin/content-access](http://localhost:8890/admin/content-access) · `compliance` | 按授权范围申请正文，双人批准后限时查看，审计留痕。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-04 | 内容审核联动 | P0 | 兼容 | [/admin/moderation](http://localhost:8890/admin/moderation) · `admin` | 调整审核阈值及敏感词，按违规记录复核。外部审核服务需单独验证。 | [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) |
| SEC-05 | 注入与 DLP | P1 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 配置受支持的前后置护栏，核查脱敏及命中。第三方 DLP 待验。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-06 | 合规义务台账 | P0 | 本地 | [/admin/compliance](http://localhost:8890/admin/compliance) · `admin` | 维护合规依据和有效期，到期检查开户开关及异常记录。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-07 | 风控引擎 | P1 | 部分 | [/admin/moderation](http://localhost:8890/admin/moderation) · `admin` | 已有内容阈值和短信黑名单。注册、调用、充值统一行为风控未齐。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-08 | 合规报表 | P1 | 部分 | [/admin/governance](http://localhost:8890/admin/governance) · `admin` | 核对留存、保全和审计证据。监管报表模板及自动报送待补。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-09 | 安全策略版本化与仿真 | P1 | 部分 | [/admin/intelligence](http://localhost:8890/admin/intelligence) · `admin` | 支持基于证据的规则预览和版本发布，缺少全局跨策略仿真。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-10 | 护栏策略编排 | P1 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 按资源配置护栏，先试检再发布。外部服务失败策略覆盖不足。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| OBS-01 | 调用日志检索 | P0 | 本地 | [/admin/insights](http://localhost:8890/admin/insights) · `admin` | 按请求、租户、模型和渠道查找调用，区分成功、失败和未知。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-02 | 指标看板 | P0 | 本地 | [/admin/insights](http://localhost:8890/admin/insights) · `admin` | 对比用量、吞吐、延迟及错误，按授权维度下钻并查看样本数。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-03 | 操作审计日志 | P0 | 本地 | [/admin/system/audit](http://localhost:8890/admin/system/audit) · `admin` | 按对象、操作或人员筛选，查看变更前后字段与复核原因。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-04 | OTel 追踪 | P1 | 兼容 | [/admin/lens](http://localhost:8890/admin/lens) · `admin` | 导入授权链路文件检查跨度和父子关系，外部采集器需部署验证。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-05 | 留存策略引擎 | P0 | 部分 | [/admin/governance](http://localhost:8890/admin/governance) · `admin` | 核对留存期限、冻结、解除及存储证据。销毁和基础设施保持只读。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-06 | 回放与导出 | P1 | 部分 | [/admin/lens](http://localhost:8890/admin/lens) · `admin` | 查看时间线并导出调查证据，跨提供商生产回放未验。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-07 | 质量抽检 | P2 | 部分 | [/admin/intelligence](http://localhost:8890/admin/intelligence) · `admin` | 查看评测与人工复核样本。质量评分自动回流调度待补。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-08 | 日志采样与全量策略 | P0 | 部分 | [/admin/departments](http://localhost:8890/admin/departments) · `admin` | 计量和审计全量记录。部门正文采样需审批，客户组织按现有留存策略处理，暂不支持逐组织调低采样率。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-09 | 单调用诊断瀑布 | P1 | 本地 | [/admin/insights](http://localhost:8890/admin/insights) · `admin` | 按请求查看重试、渠道和耗时，缺失阶段不会推测耗时。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-10 | 团队级日志路由与 opt-out | P1 | 部分 | [/admin/customer-management](http://localhost:8890/admin/customer-management) · `admin` | 可关闭外部观测转发，保留计量与审计。按团队多目的地投递待补。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-11 | 智能观测层（Lens 净室复刻） | P1 | 部分 | [/admin/lens-insights](http://localhost:8890/admin/lens-insights) · `admin` | 查看组织摘要、异常信号及成本，开发者时间线按角色单独开放。未核实上游全部功能等价。 | [lens](../../apps/portal_web/e2e/lens.e2e.ts) |
| OBS-12 | 观测-策略闭环 | P1 | 部分 | [/admin/intelligence](http://localhost:8890/admin/intelligence) · `admin` | 调查后复核证据和策略效果，再提交规则。自动归因到策略效果仍需补齐。 | [intelligence](../../apps/portal_web/e2e/intelligence.e2e.ts) |
| OPS-01 | 失败分析面板 | P0 | 本地 | [/admin/insights](http://localhost:8890/admin/insights) · `admin` | 按错误和版本查失败请求，沿尝试记录定位异常渠道。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| OPS-02 | 告警中心 | P0 | 部分 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 定义升级次数、认领或静默告警并跟踪恢复。外部值班通知未接入。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| OPS-03 | 自动诊断与预案 | P1 | 部分 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 根据任务提示核查原因及重试资格，自动执行预案不开放。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| OPS-04 | 多活部署 | P0 | 外验 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 单机容器验证了复制和主从切换。未验证跨机多活及站点容灾。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| OPS-05 | 弹性伸缩 | P1 | 外验 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 查看只读伸缩快照、目标负载、当前和期望副本及最近变更。本地为模拟，生产需挂载集群快照。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| OPS-06 | 发布与回滚 | P1 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 版本流量支持测试组、灰度、全量和回退。基础设施发布只读。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| OPS-07 | 备份演练 | P1 | 外验 | [/admin/governance](http://localhost:8890/admin/governance) · `admin` | 检查归档抽检和保全记录，需独立全量恢复演练。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| OPS-08 | 公共状态页 | P1 | 本地 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 发布事件、维护与恢复通报，公开页面展示近期调用和验真，可用 Atom 订阅。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| POR-01 | Portal 首页 | P0 | 本地 | [/admin/my/overview](http://localhost:8890/admin/my/overview) · `demo` | 统一登录后按角色进入工作台，客户从开户、签发到调用逐步检查。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| POR-02 | 概览仪表盘 | P0 | 本地 | [/admin/overview](http://localhost:8890/admin/overview) · `admin` | 查看运营汇总、费用与异常趋势，点击日期下钻到明细。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| POR-03 | Playground | P1 | 沙箱 | [/admin/my/overview](http://localhost:8890/admin/my/overview) · `demo` | 配置采样参数，确认用量后试用、比对或停止生成。自动测试模拟流式响应。 | [playground](../../apps/portal_web/e2e/playground.e2e.ts) |
| POR-04 | 文档中心 | P1 | 本地 | [/admin/my/overview](http://localhost:8890/admin/my/overview) · `demo` | 按模型查看命令行、Python 与 Node 示例，令牌只用占位符。 | [playground](../../apps/portal_web/e2e/playground.e2e.ts) |
| POR-05 | 审批流引擎 | P1 | 部分 | [/admin/approvals](http://localhost:8890/admin/approvals) · `admin` | 待办页处理价格、财务等变更。目录、工单和授权复核在原业务页，尚无通用流程编排。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| POR-06 | 消息中心 | P1 | 部分 | [/admin/my/notifications](http://localhost:8890/admin/my/notifications) · `demo` | 查看站内提醒和未读，核对导出、账单和工单消息。外部投递待验。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| POR-07 | 全局命令面板 | P2 | 部分 | [/admin/overview](http://localhost:8890/admin/overview) · `admin` | 使用 Ctrl 或 Command 加 K 搜索授权菜单，尚不能直接执行所有业务动作。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| POR-08 | 新手引导与任务清单 | P1 | 本地 | [/admin/my/overview](http://localhost:8890/admin/my/overview) · `demo` | 按开户、模型、临时令牌、首次请求和用量记录逐项检查接入。 | [playground](../../apps/portal_web/e2e/playground.e2e.ts) |
| POR-09 | 统一管理后台扩展 | P1 | 部分 | [/admin/gateway](http://localhost:8890/admin/gateway) · `admin` | 按角色管理网关与观测，部分底层开源能力仅能查看或仍由部署控制。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| FIN-01 | 四级预算 | P0 | 部分 | [/admin/departments](http://localhost:8890/admin/departments) · `admin` | 设置部门、项目和令牌预算，查看超额拒绝。四级同一原子预占与组织全局重置未完备。 | [budget-checks](../../apps/portal_web/e2e/budget-checks.e2e.ts) |
| FIN-02 | 归属治理 | P1 | 部分 | [/admin/governance](http://localhost:8890/admin/governance) · `admin` | 未归属项目进入差异清单并阻止复核，缺少调用前全量标签隔离队列。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| FIN-03 | Showback 报表 | P1 | 部分 | [/admin/cost-report](http://localhost:8890/admin/cost-report) · `lead1` | 按部门、项目和模型汇总，导出核算。完整周报和自动建议待补。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| FIN-04 | Chargeback 结算 | P2 | 部分 | [/admin/governance](http://localhost:8890/admin/governance) · `admin` | 按组核对、复核、导出、登记过账或冲正。外部财务接口和完整 FOCUS 映射待补。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| FIN-05 | 共享成本分摊 | P2 | 本地 | [/admin/governance](http://localhost:8890/admin/governance) · `admin` | 在供应商账单内勾选平台运营费。按均摊、固定基点或推理成本分配，独立列入导出。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| FIN-06 | 优化建议引擎 | P1 | 部分 | [/admin/intelligence](http://localhost:8890/admin/intelligence) · `admin` | 用成本异常和用量信号定位优化方向。闲置密钥与降档收益清单未齐。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| FIN-07 | 预算审批流 | P1 | 部分 | [/admin/departments](http://localhost:8890/admin/departments) · `admin` | 部门预算可核查并复查，申请侧全层级预算审批待补。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| VER-01 | 探针题库管理 | P1 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 查看题库、基线与授权采样，支持下载。在线编辑与分级审题需完善。 | [probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| VER-02 | 准入测试流水线 | P1 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 正式对话模型按基线与全量报告拦截上架。非对话及组合独立探针未齐。 | [probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| VER-03 | 持续抽检调度 | P1 | 部分 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 查看周期抽检任务和历史，授权上游实际调度需验收。 | [probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| VER-04 | 混入检测 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 查看混入信号和对照结论，对异常发起复核与重测。 | [probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| VER-05 | 处置联动 | P1 | 部分 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 复核未通过的供给限制目录发布，自动工单及存量流量切换未齐。 | [probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| VER-06 | 验真公示页 | P2 | 本地 | [/admin/catalog](http://localhost:8890/admin/catalog) · `admin` | 从广场进入服务状态页查看正式结论和最近抽检时间。沙箱不显示通过。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| VER-07 | 验真基线版本管理 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels) · `admin` | 记录独立基线和版本，部署或题库改变后重新核查有效性。 | [probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| OPE-01 | 客户管理 | P2 | 部分 | [/admin/customer-management](http://localhost:8890/admin/customer-management) · `admin` | 管理客户组织、成员与用量，客户全周期分层运营待补。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-02 | 增长工具 | P2 | 沙箱 | [/admin/payments](http://localhost:8890/admin/payments) · `admin` | 财务设置赠点数和有效期，生成七天试用邀请。双方各领取一次，禁止自邀、循环及重复领取。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-03 | 工单系统 | P1 | 沙箱 | [/admin/payments](http://localhost:8890/admin/payments) · `admin` | 客户账单页发起工单，运营分派、答复和结案。赔付经双人复核记入模拟赠额。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-04 | 开放平台管理 | P2 | 本地 | [/admin/payments](http://localhost:8890/admin/payments) · `admin` | 绑定应用专用令牌，财务核准分成基点与月额度。按生效期间计费出具报表，不自动转账。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-05 | 经营看板 | P1 | 部分 | [/admin/payments](http://localhost:8890/admin/payments) · `admin` | 按渠道与口径核对成本、计费、估算毛利及客户留存。尚未计入运营分摊与完整生命周期价值。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-06 | SLA 赔付自动化 | P2 | 部分 | [/admin/payments](http://localhost:8890/admin/payments) · `admin` | 工单支持时限和赔付复核，故障影响自动计算未接入。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-07 | 套餐售卖与续费运营 | P1 | 沙箱 | [/admin/plans](http://localhost:8890/admin/plans) · `admin` | 设置试用额度和周期。试用、转正、续订、升降级及退订按本地试运行账本核算。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| PRX-01 | 链式代理节点管理 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 运行中心仅核查内部实验隔离结果，节点配置由授权运维管理。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| PRX-02 | 出口六阶段验证 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 仅能检查隔离任务和已有报告，尚无完整出口验证记录。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| PRX-03 | 账号-IP 亲和绑定 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 内部实验不开放给公众，账号与出口绑定无独立看板。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| PRX-04 | 代理健康与故障转移 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 现有任务仅检查隔离边界，不代表出口故障转移已验证。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| PRX-05 | 出口审计 | P2 | 隔离 | [/admin/system/audit](http://localhost:8890/admin/system/audit) · `admin` | 按操作留存审计，独立出口审计与审批导出尚缺。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| SUB-01 | 订阅凭据保险箱 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 检查实验凭据范围和隔离结果，独立保险箱生命周期管理尚缺。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| SUB-02 | 订阅协议适配器（净室） | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 仅保留获授权的实验渠道测试与报告，不对外开放第三方订阅转接。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| SUB-03 | 账号池轮换与会话亲和 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 现有实验检查不包含账号池分配与轮换服务。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| SUB-04 | 配额跟踪与冷却 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 渠道配额不能代表个人订阅余量，独立冷却监控未接入。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| SUB-05 | 风控检测与退役 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime) · `admin` | 通过运行历史核对实验隔离异常，订阅风险退役工作流尚缺。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
