# 枢衡 v1.9 逐项核对

链接旁列出可查看说明的演示账号。demo 从客户入口登录，其余从员工入口登录。用例列定位同域浏览器场景，不能证明该行所有分支均已通过。原清单保留流程、验收用例和代码锚点。

[可筛选清单](shuheng-items.html) · [21 项联调与实测](integration21.md) · [前轮验证](shuheng-completion.md) · [原清单](../proposals/shuheng-v1.9/matrix.md)

| 优先级 | 总计 | 本地 | 部分 | 联测 | 沙箱 | 外验 | 隔离 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P0 | 59 | 49 | 0 | 8 | 1 | 1 | 0 |
| P1 | 78 | 61 | 0 | 12 | 4 | 1 | 0 |
| P2 | 27 | 13 | 0 | 1 | 3 | 0 | 10 |
| 合计 | 164 | 123 | 0 | 21 | 8 | 2 | 10 |

- 本地　已落地的本地业务路径，限说明所列范围
- 部分　有入口或部分逻辑，仍缺具体行为
- 联测　已开展 SDK、真实套餐或隔离服务联测。范围见联调报告，生产条件另验
- 沙箱　模拟资金或模拟外部依赖
- 外验　依赖真实集群、故障域或恢复演练
- 隔离　仅内部实验边界，未开放生产能力

| 编号 | 功能 | 优先级 | 边界 | 本机入口 | 操作及验证范围 | 同域场景 |
| --- | --- | --- | --- | --- | --- | --- |
| GW-01 | OpenAI 兼容接口 | P0 | 联测 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-01) · `admin` | 在网关选择公开模型，预检对话、向量及模型列表。运行中心按模型核对真实套餐回执。公开渠道须独立验收。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-02 | Anthropic 兼容接口 | P0 | 联测 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-02) · `admin` | 预检消息、系统提示和停止序列，确认路由启用消息到对话转换。核对返回用量和工具块。已用 Anthropic SDK 与本地上游联测。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-03 | 协议转换引擎 | P0 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-03) · `admin` | 分别预检消息和对话入口，核对工具、图像、停止序列与增量映射。新增适配器由部署者登记。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-04 | 流式转发 | P0 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-04) · `admin` | 勾选流式转发，核对首包附加耗时、中断次数和已产出用量。启用出站审核时会缓冲输出。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-05 | 模型别名服务 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=GW-05) · `admin` | 配置虚拟模型及目标，仿真后复核发布，核对回读和回退版本。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-06 | 接口版本管理 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=GW-06) · `admin` | 按接口选择 v2 试用主体，设 v1 公告日期。全部开放 v2 后方能启用到期停用，按 UTC 零点执行。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| GW-07 | 管理 OpenAPI/gRPC | P1 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-07) · `admin` | 下载接口规范与协议，核对 gRPC 服务版本。管理方法复用门户权限，探测通过后仍需验证业务授权。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-08 | 多模态接口族 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=GW-08) · `admin` | 分别登记图片生成、语音转写和重排模型。图片最多 10 张，转写限 16 位 PCM WAV，按张、向上取整秒数或词元核对用量。 | [channel-models](../../apps/portal_web/e2e/channel-models.e2e.ts) |
| GW-09 | 请求规范化 | P0 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-09) · `admin` | 选模型并填写参数，预检上下文和输出上限。只验协议字段时不会检查实际模型窗口。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-10 | 统一错误码与响应头规范 | P0 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-10) · `admin` | 按最近错误及请求号下钻，查看上游状态和处理建议。限流遵循 Retry-After，敏感错误正文不回传。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-11 | 请求幂等 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=GW-11) · `admin` | 设置 60 至 86400 秒幂等窗口。相同令牌、路径和请求使用相同幂等键，重复请求返回 409 和原状态，避免重复计费。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| GW-12 | 结构化输出与工具调用一致性 | P1 | 联测 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-12) · `admin` | 选择指定工具或结构化输出并预检。核对工具名称、入参与输出类型。SDK 联测使用本地上游，目标模型须单独试跑。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-13 | 批量与异步任务 | P2 | 本地 | [/admin/my/overview](http://localhost:8890/admin/my/overview?topic=GW-13) · `demo` | 上传批次，核对逐行状态与用量，用原令牌取回加密保存的结果。取消只影响未执行项，批次文件限 50 行。 | [batch](../../apps/portal_web/e2e/batch.e2e.ts) |
| GW-14 | 三路径接入 | P1 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-14) · `admin` | 在协议目录预检转换和原生请求。Google 原生限单候选非流式文本。透传须绑定已登记资源、授权标签与按次售价，按请求号核对用量。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| GW-15 | MCP/Agent 网关接入 | P2 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-15) · `admin` | 查看 MCP、A2A 及智能体的调用数、失败和用量。仅开放受控文本工具，最近记录按进程统计，模型用量不重复加计。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts) |
| GW-16 | 网关运行配置后台 | P1 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=GW-16) · `admin` | 在受信服务地址中登记试跑、采集或网关地址，交另一人复核。引用地址后发布并回读。停用登记不会撤销已下发的网关配置，需先下线引用资源。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| CH-01 | 渠道 CRUD 与启停 | P0 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-01) · `admin` | 按模型创建渠道，填写端点、密钥和权重。启停后检查投影结果再归档。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| CH-02 | 渠道健康探测 | P0 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-02) · `admin` | 在渠道预案设置失败摘除、恢复观察次数和提醒。巡检后查看投影与工单，恢复后反复失败交人工核查。 | [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| CH-03 | 模型目录 | P0 | 本地 | [/admin/catalog](http://localhost:8890/admin/catalog?topic=CH-03) · `admin` | 从渠道与价目中选择候选模型。核对能力、上下文、输出上限与接入文档。向量模型用文本输入和向量输出，重排模型需增加文档列表并输出评分。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) |
| CH-04 | 双轨凭据建档 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-04) · `admin` | 按量渠道单独登记。企业订阅地址由 Gateway 管理登记，交另一人复核后可选。个人套餐在渠道页独立授权，禁止用于企业订阅或公开调用。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| CH-05 | 上游凭证管理 | P0 | 联测 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-05) · `admin` | 登记凭据，设临期提醒。轮换后试跑并核对旧版读取。托管模式先由部署方接入 OpenBao，管理页只显示掩码。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| CH-06 | 渠道测试台 | P0 | 联测 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-06) · `admin` | 选择绑定版本试跑固定样本，核对协议和实际用量。运行中心可按任务查看套餐回执与试算，个人套餐不得用于公开上架。 | [plan-receipts](../../apps/portal_web/e2e/plan-receipts.e2e.ts) |
| CH-07 | 验真准入卡点 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-07) · `admin` | 在供应商准入启用门禁，完成当前版本试跑、验真和独立复核再放行。正式新渠道默认启用，存量渠道需逐一开启。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| CH-08 | 模型上下架流程 | P1 | 本地 | [/admin/catalog](http://localhost:8890/admin/catalog?topic=CH-08) · `admin` | 填写版本、授权单编号、变更和公告。通过检查后提交，另一位运营人员在待复核中发布。目录灰度只影响展示，流量比例请在渠道页设置。下架前填写迁移方案。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) |
| CH-09 | 自托管渠道纳管 | P1 | 联测 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-09) · `admin` | 登记自托管端点，在供应商快照刷新并发与排队。采集器按模型匹配指标。缺失值不能当零，采集失败请检查服务和证书。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| CH-10 | 上游余额/配额同步 | P1 | 联测 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-10) · `admin` | 设余额与配额阈值并同步，在供应商快照核对权重和摘除原因。在 Gateway 管理为该渠道登记供应商采集地址并交他人复核。个人套餐回执不含余额。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| CH-11 | 上游价格同步 | P1 | 联测 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-11) · `admin` | 同步报价并核对人民币平价差异，再提交调价。报价变化后须撤回过期提案。未接采集器时的手工快照只供演练，外币与阶梯价须人工核查。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| CH-12 | 上架 SKU 管理 | P1 | 本地 | [/admin/catalog](http://localhost:8890/admin/catalog?topic=CH-12) · `admin` | 选单模型、组合或套餐，设置顺序、价目、毛利门槛和范围，检查试跑与验真，再提交复核、灰度。下架套餐时逐项处理迁移名单。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) |
| CH-13 | 提供商日预算与动态限流 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=CH-13) · `admin` | 选择日成本范围、预算和借用份额，核对同步后的权重与请求速率。超限摘除按同步周期执行，逐次硬限制在预算策略中配置。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| RT-01 | 路由策略引擎 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-01) · `admin` | 按业务目标配置选路，先仿真，审批后检查生效版本。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-02 | 熔断器 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-02) · `admin` | 设置失败阈值和冷却期，核对熔断与半开探测结果。多实例共用存储时由一个探测请求验证恢复。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-03 | 重试与 failover | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-03) · `admin` | 设置可重试条件、次数和总时限，在观测页核对渠道尝试。参数、鉴权及内容拒绝不重试。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-04 | 降级链 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-04) · `admin` | 指定备用模型与兜底话术，仿真后发布。核对响应降级标记及尝试记录，避免把固定话术算作模型产出。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-05 | 入口限流 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-05) · `admin` | 按租户、令牌、模型及来源设置速率，检查限流与部署预算拒绝。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-06 | 路由档位与标签路由 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-06) · `admin` | 设置质量、成本或均衡偏好，要求目标标签并检查候选。仿真确认地域与预算约束后送审。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-07 | 会话亲和 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-07) · `admin` | 启用会话亲和，用同一令牌、模型及会话号重复调用。核对共享存储与实际渠道，原渠道不可用会重新选路。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-08 | 灰度分流 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=RT-08) · `admin` | 从测试组逐步放量，按阶段回读。此处控制真实流量，目录展示另设。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-09 | 语义缓存 | P2 | 联测 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-09) · `admin` | 核查授权，选择已登记的语义后端，设相似度和有效期。仿真后由他人审批。只对已授权的单轮非流式文本生效，检查命中与等待统计。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-10 | 排队与削峰 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-10) · `admin` | 设置并发饱和时快速失败或限时排队，核对等待上限和队列深度。超时后按错误建议退避。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-11 | 超时预算编排 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-11) · `admin` | 分别设连接、首包与总时限，模拟多次尝试。重试和退避共用剩余总预算。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-12 | 成本感知路由 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-12) · `admin` | 按质量门槛过滤候选，比较预估成本与失败重试影响，可查选路依据。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-13 | 复杂路由规则引擎 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-13) · `admin` | 逐条配置条件、目标和优先级，先仿真，再通过影子规则比较首个命中与预算降档结果，复核后放量。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-14 | 质量-成本联合优化 | P2 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-14) · `admin` | 结合质量评分设置实验分流与成本溢价上限，比较两组效果后由人工复核调整。不会自动改写已发布策略。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| RT-15 | 路由分组与虚拟模型 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=RT-15) · `admin` | 选择分组和别名目标，预览生效配置后复核发布。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| IAM-01 | 租户体系 | P0 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=IAM-01) · `admin` | 新建客户组织，核查成员和账务归属。在客户组织详情冻结，完成未结事项后关闭组织，历史记录保留。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| IAM-02 | 认证中心 | P0 | 联测 | [/admin/system/accounts](http://localhost:8890/admin/system/accounts?topic=IAM-02) · `admin` | 区分员工和客户身份域，登录后核对账号与二次认证。已联测本机 Keycloak 与 LDAP，企业 SAML 需对接实际身份源。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-03 | RBAC 角色模型 | P0 | 本地 | [/admin/system/roles](http://localhost:8890/admin/system/roles?topic=IAM-03) · `admin` | 检查角色功能点与资源范围，登录后按授权显示菜单和操作。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-04 | ABAC 策略引擎 | P0 | 本地 | [/admin/key-policies](http://localhost:8890/admin/key-policies?topic=IAM-04) · `admin` | 按部门、模型与签发条件仿真，逐层核对上级限制。时段和网段结合令牌及路由策略判断，功能权限由角色控制。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-05 | 用户管理界面 | P0 | 本地 | [/admin/my/members](http://localhost:8890/admin/my/members?topic=IAM-05) · `demo` | 按角色或状态筛选成员，核对月用量和令牌限额。批量停用后可只重试仍勾选的失败成员。 | [detail-controls](../../apps/portal_web/e2e/detail-controls.e2e.ts) |
| IAM-06 | 组织层级 | P1 | 本地 | [/admin/departments](http://localhost:8890/admin/departments?topic=IAM-06) · `admin` | 从部门树逐层检查上级、项目、人员和应用令牌。调岗前核对原项目授权，签发及修改时同时校验祖先限制。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) |
| IAM-07 | 实名与目录同步 | P0 | 联测 | [/admin/employees](http://localhost:8890/admin/employees?topic=IAM-07) · `admin` | 预览目录增量，核对身份与序号。离职冻结账号并回收令牌，调岗后重新授权。已联测合成 SCIM 身份，真实实名源另验。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) |
| IAM-08 | 权限审计与复核 | P0 | 本地 | [/admin/system/roles](http://localhost:8890/admin/system/roles?topic=IAM-08) · `admin` | 查看角色和授权复核，导出权限快照，对照令牌范围和审计记录。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-09 | 会话与设备管理 | P1 | 联测 | [/admin/system/accounts](http://localhost:8890/admin/system/accounts?topic=IAM-09) · `admin` | 在顶部设备入口核对身份域及认证状态，可信任或撤销设备、远程下线。门户下线只影响门户，全局退出需身份源送达注销事件。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| IAM-10 | JWT 认证与 break-glass | P1 | 联测 | [/admin/system/accounts](http://localhost:8890/admin/system/accounts?topic=IAM-10) · `admin` | 登记两名备用管理员。主域故障时登录备用域并完成多因素认证，由另一人限时复核。恢复后终止授权并验证访问已收回。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-01 | Key 生命周期 | P0 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens?topic=KEY-01) · `demo` | 签发后仅显示一次原文，查看有效期与范围，可停用、恢复或吊销。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-02 | Key 级策略 | P0 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens?topic=KEY-02) · `demo` | 按模型、来源、调用端点、时间、预算和速率设置令牌限制。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-03 | Key 监控告警 | P0 | 本地 | [/admin/my/notifications](http://localhost:8890/admin/my/notifications?topic=KEY-03) · `demo` | 在分级提醒中开启单钥突增和地区变化预警，执行检查，结合用量页小时曲线复核。地区判断依赖受信网段。 | [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| KEY-04 | 双 Key 平滑轮换 | P1 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens?topic=KEY-04) · `demo` | 发起轮换，检查新令牌并行期和旧令牌回收，不复制原文到工单。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-05 | 泄露应急处置 | P1 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens?topic=KEY-05) · `demo` | 核对令牌近期调用和费用，确认尾号后紧急换发。原令牌无宽限，确认网关回收后才显示新密钥一次。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-06 | 临时凭证 | P2 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens?topic=KEY-06) · `demo` | 为短期任务限定模型和有效期，过期后检查回收状态。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| KEY-07 | 密钥环境与分组 | P1 | 本地 | [/admin/my/tokens](http://localhost:8890/admin/my/tokens?topic=KEY-07) · `demo` | 签发时确定环境与应用分组。管理员在客户管理设独立预算及速率，核对同组共享上限。分组共用组织钱包。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| KEY-08 | 密钥策略钩子与命名规范 | P1 | 本地 | [/admin/key-policies](http://localhost:8890/admin/key-policies?topic=KEY-08) · `admin` | 设置名称和可选模型范围，签发时校验并保留操作记录。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| BIL-01 | 逐调用计量 | P0 | 本地 | [/admin/my/usage](http://localhost:8890/admin/my/usage?topic=BIL-01) · `demo` | 按请求查输入输出、缓存、渠道、计量来源、成功状态和价目版本。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-02 | 计价公式引擎 | P0 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books?topic=BIL-02) · `admin` | 逐行设置成本、倍率、阶梯、专属价与计费规则，用样例试算后提交复核。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-03 | 计费流水 | P0 | 本地 | [/admin/statements](http://localhost:8890/admin/statements?topic=BIL-03) · `admin` | 按结算键关联调用和复式分录，用日对账核查缺失、差额与重复影响。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-04 | 账单与导出 | P0 | 本地 | [/admin/my/billing](http://localhost:8890/admin/my/billing?topic=BIL-04) · `demo` | 查看月结单与逐笔明细，申请后台 Excel，收到通知后在有效期内下载。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| BIL-05 | 成本分摊引擎 | P0 | 本地 | [/admin/governance](http://localhost:8890/admin/governance?topic=BIL-05) · `admin` | 按部门、项目和渠道核对成本。平台运营费按均摊、基点或用量单列。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| BIL-06 | 定价灰度与回滚 | P1 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books?topic=BIL-06) · `admin` | 选择客户试用范围和生效时间，预览差异后送审。核对灰度命中、到期回退和原价目版本。 | [point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts) |
| BIL-07 | 成本收益看板 | P1 | 本地 | [/admin/overview](http://localhost:8890/admin/overview?topic=BIL-07) · `admin` | 按账期展开渠道损益，分别核对按量收入、套餐分摊、点点价值和采购成本。缺价时暂停毛利估算。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| BIL-08 | 缓存/峰谷/套餐计价 | P1 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books?topic=BIL-08) · `admin` | 设置缓存读写价、输入阶梯和条件倍率。套餐额度另在套餐页维护。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-09 | 调账工作台 | P1 | 本地 | [/admin/customer-orgs](http://localhost:8890/admin/customer-orgs?topic=BIL-09) · `admin` | 核实账单和凭证后申请调账，由另一人复核并检查余额记录。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-10 | 每日对账 | P0 | 本地 | [/admin/statements](http://localhost:8890/admin/statements?topic=BIL-10) · `admin` | 每天核对调用和分录，差异按组织挂起出账，修正后在运行中心重试。 | [closing](../../apps/portal_web/e2e/closing.e2e.ts) |
| BIL-11 | 计费规则规范 | P0 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books?topic=BIL-11) · `admin` | 按价目版本配置币种、失败计费和舍入，零价与缺价分开核对。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-12 | 账单订阅与预算预测 | P1 | 联测 | [/admin/my/billing](http://localhost:8890/admin/my/billing?topic=BIL-12) · `demo` | 选择账单频率、管理员邮件和签名回调，查看近 7 天、30 天预测。最近投递记录显示次数和应答，受理后仍需核实终端收件。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| BIL-13 | 计费↔点点换算规则引擎 | P0 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books?topic=BIL-13) · `admin` | 按时段、模型和客户组试算点数，查看费率版本、实算和舍入尾差。 | [staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| BIL-14 | 组合模型计费 | P1 | 本地 | [/admin/catalog](http://localhost:8890/admin/catalog?topic=BIL-14) · `admin` | 选择组合策略与成员顺序，试算阶段失败和毛利。发布后按实际产出阶段核对成本与差额，限非流式文本对话。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) |
| BIL-15 | 点点价目与汇率管理 | P0 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books?topic=BIL-15) · `admin` | 设置点点价格、兑换比例和生效版本，回放用量并核对灰度及退回版本。历史分录使用结算时的汇率。 | [point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts) |
| BIL-16 | tag 预算与程序化 spend 报告 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=BIL-16) · `admin` | 配置标签预算和必要属性，按模型、成员、标签和扣费方式筛选支出。核对接口地址及导出，多标签同一调用只计一次。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| CUS-01 | 客户三级模型 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=CUS-01) · `admin` | 按组织、团队和成员维护归属，核对管理员、成员状态及预算版本。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| CUS-02 | 客户归因口径 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=CUS-02) · `admin` | 设置可信归因和强制校验，按标签筛选，导出时避免跨标签重复合计。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| CUS-03 | 客户预算与通知 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=CUS-03) · `admin` | 调整组织及成员预算，按阈值检查通知记录和预算变更历史。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| CUS-04 | 客户管理配置台 | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=CUS-04) · `admin` | 同一入口管理门户客户、版本与用量，独立引擎客户在实验页按权限访问。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| WAL-01 | 余额账户 | P0 | 本地 | [/admin/my/billing](http://localhost:8890/admin/my/billing?topic=WAL-01) · `demo` | 区分实付、赠送、已用和可用，结合订单与消费明细核查余额。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-02 | 充值支付 | P0 | 沙箱 | [/admin/payments](http://localhost:8890/admin/payments?topic=WAL-02) · `admin` | 在客户账单模拟支付、回调丢失及重发。财务查单补账并核对三方记录，对公转账核实回单，未收付真实资金。 | [sandbox-payments](../../apps/portal_web/e2e/sandbox-payments.e2e.ts) |
| WAL-03 | 预警与停服 | P0 | 本地 | [/admin/my/notifications](http://localhost:8890/admin/my/notifications?topic=WAL-03) · `demo` | 设置余额和用量分级阈值，核对提醒与欠费拦截。充值后复查余额，信用逾期另按授信规则处理。 | [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| WAL-04 | 预扣与硬拦截 | P0 | 本地 | [/admin/customer-orgs](http://localhost:8890/admin/customer-orgs?topic=WAL-04) · `admin` | 检查实付、赠送、计划额度和待结算占用。请求前同时校验账户与令牌上限，失败释放预占，按实际产出结算。 | [point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts) |
| WAL-05 | 发票管理 | P1 | 沙箱 | [/admin/payments](http://localhost:8890/admin/payments?topic=WAL-05) · `admin` | 对照月结账单审核发票，线下开具后登记回执，红冲关联原票。演示环境不连接税务系统。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| WAL-06 | 退款流程 | P1 | 沙箱 | [/admin/refunds](http://localhost:8890/admin/refunds?topic=WAL-06) · `admin` | 检查支付原单、退款上限和实付冻结。另一人批准后在沙箱执行并对账，驳回时解冻，对公退款登记回单。 | [sandbox-payments](../../apps/portal_web/e2e/sandbox-payments.e2e.ts) |
| WAL-07 | 兑换码系统 | P2 | 本地 | [/admin/redeem](http://localhost:8890/admin/redeem?topic=WAL-07) · `admin` | 按批次设置金额、有效期和资金属性，复核后兑换，核对剩余数量。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-08 | 订阅套餐 | P2 | 沙箱 | [/admin/plans](http://localhost:8890/admin/plans?topic=WAL-08) · `admin` | 设置周期、额度、模型和结算方式。余额套餐只扣组织实付余额，退订按剩余额度退回。外部支付仍须单独验收。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| WAL-09 | 企业授信与后付费 | P1 | 本地 | [/admin/statements](http://localhost:8890/admin/statements?topic=WAL-09) · `admin` | 复核授信和付款期限，核销回款、处理逾期，按月查出账结果。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| WAL-10 | 自动充值 | P2 | 沙箱 | [/admin/my/billing](http://localhost:8890/admin/my/billing?topic=WAL-10) · `demo` | 设置补点触发线、单次点数与日限额。勾选实付余额并确认金额后立即核验，价目变化时暂停。外部账户代扣仅演练。 | [point-wallet](../../apps/portal_web/e2e/point-wallet.e2e.ts) |
| WAL-11 | 点点账户 | P0 | 本地 | [/admin/price-books](http://localhost:8890/admin/price-books?topic=WAL-11) · `admin` | 设置点点汇率和价格版本，核对套餐优先与赠送到期顺序。实付余额订阅和补点可按流水号与资金账核对。 | [point-wallet](../../apps/portal_web/e2e/point-wallet.e2e.ts) |
| WAL-12 | 套餐 SKU 与额度池 | P0 | 本地 | [/admin/plans](http://localhost:8890/admin/plans?topic=WAL-12) · `admin` | 设置周期、模型、额度桶、并发及超额规则，试算升级与续订，检查预占、用量恢复及套餐下架迁移名单。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| SEC-01 | 速率限制配置台 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=SEC-01) · `admin` | 仿真和复核限流规则，结合网关拒绝记录核实范围、速率和并发。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-02 | 访问管控策略 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=SEC-02) · `admin` | 配置可信地址段、区域及接口范围，结合令牌的来源和时段限制试算。核对拒绝日志，未知来源不能冒用已登记区域。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| SEC-03 | 加密与脱敏 | P0 | 本地 | [/admin/content-access](http://localhost:8890/admin/content-access?topic=SEC-03) · `compliance` | 按授权范围申请正文，双人批准后限时查看，审计留痕。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-04 | 内容审核联动 | P0 | 联测 | [/admin/moderation](http://localhost:8890/admin/moderation?topic=SEC-04) · `admin` | 分别选择输入与输出处置。外审先核准送审范围、探测服务并设故障策略。试验脱敏后发布，核对版本、命中与申诉。 | [services](../../apps/portal_web/e2e/services.e2e.ts) |
| SEC-05 | 注入与 DLP | P1 | 联测 | [/admin/moderation](http://localhost:8890/admin/moderation?topic=SEC-05) · `admin` | 勾选注入、手机、邮箱、证件或姓名，验证替换并查看告警。检查流式输出截断与降级记录。姓名匹配限已设模式。 | [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) |
| SEC-06 | 合规义务台账 | P0 | 本地 | [/admin/compliance](http://localhost:8890/admin/compliance?topic=SEC-06) · `admin` | 维护合规依据和有效期，到期检查开户开关及异常记录。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) |
| SEC-07 | 风控引擎 | P1 | 本地 | [/admin/moderation](http://localhost:8890/admin/moderation?topic=SEC-07) · `admin` | 按注册来源、邀请及充值账号设置十分钟限额，按需开启一次性算术核验、多因素认证及限制名单。调用频控在路由页。 | [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) |
| SEC-08 | 合规报表 | P1 | 本地 | [/admin/governance](http://localhost:8890/admin/governance?topic=SEC-08) · `admin` | 选择监管、等保或 ISO 取证口径，核对导出时间与范围。下载的是核验底表，正式报送和认证由责任人办理。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| SEC-09 | 安全策略版本化与仿真 | P1 | 本地 | [/admin/moderation](http://localhost:8890/admin/moderation?topic=SEC-09) · `admin` | 对照当前与拟发布版本，试验样本并核对近期标签命中，30 分钟内说明原因并提交。选历史版本重新试验并发布，核对共享配置回读。 | [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) |
| SEC-10 | 护栏策略编排 | P1 | 本地 | [/admin/moderation](http://localhost:8890/admin/moderation?topic=SEC-10) · `admin` | 按客户、令牌和模型限定双向增强审核，选择关闭、记录、替换或拦截。网关页设护栏执行时机，严格启动由部署者开启。 | [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) |
| OBS-01 | 调用日志检索 | P0 | 本地 | [/admin/insights](http://localhost:8890/admin/insights?topic=OBS-01) · `admin` | 按请求、租户、模型和渠道查找调用，区分成功、失败和未知。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-02 | 指标看板 | P0 | 本地 | [/admin/insights](http://localhost:8890/admin/insights?topic=OBS-02) · `admin` | 对比用量、吞吐、延迟及错误，按授权维度下钻并查看样本数。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-03 | 操作审计日志 | P0 | 本地 | [/admin/system/audit](http://localhost:8890/admin/system/audit?topic=OBS-03) · `admin` | 按对象、操作或人员筛选，查看变更前后字段与复核原因。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-04 | OTel 追踪 | P1 | 联测 | [/admin/lens](http://localhost:8890/admin/lens?topic=OBS-04) · `admin` | 按会话或追踪号查询，展开网关和上游步骤。运行中心的套餐回执可直达按实际耗时重建的时间线，费用只记在父步骤。 | [lens](../../apps/portal_web/e2e/lens.e2e.ts) |
| OBS-05 | 留存策略引擎 | P0 | 本地 | [/admin/governance](http://localhost:8890/admin/governance?topic=OBS-05) · `admin` | 对照六类留存期限并申请变更，核查保全、签核和归档证据。调用与审核清理由后台执行，其余受保护记录只读核查。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| OBS-06 | 回放与导出 | P1 | 本地 | [/admin/lens](http://localhost:8890/admin/lens?topic=OBS-06) · `admin` | 打开脱敏步骤回放，按需申请证据，独立复核后本人可在 24 小时内加密导出一次。旧追踪缺少归属时须重新导入。 | [lens](../../apps/portal_web/e2e/lens.e2e.ts) |
| OBS-07 | 质量抽检 | P2 | 本地 | [/admin/intelligence](http://localhost:8890/admin/intelligence?topic=OBS-07) · `admin` | 查看质量抽检结果，选择实际渠道并人工标注。核对综合分后仿真路由变化，复核前不影响线上分流。 | [lens](../../apps/portal_web/e2e/lens.e2e.ts) |
| OBS-08 | 日志采样与全量策略 | P0 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=OBS-08) · `admin` | 按客户申请正文采样比例、授权依据和有效期，复核后生效，到期恢复全量。部门采样在组织详情申请。计量、元数据和审计保持完整。 | [zzz-customer-directory](../../apps/portal_web/e2e/zzz-customer-directory.e2e.ts) |
| OBS-09 | 单调用诊断瀑布 | P1 | 本地 | [/admin/insights](http://localhost:8890/admin/insights?topic=OBS-09) · `admin` | 按请求查看重试、渠道和耗时，缺失阶段不会推测耗时。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| OBS-10 | 团队级日志路由与 opt-out | P1 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=OBS-10) · `admin` | 在团队设站内目的地或退出投递，检查近 30 天脱敏记录并授权导出。退出不影响账务和强制审计。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| OBS-11 | 智能观测层（Lens 净室复刻） | P1 | 本地 | [/admin/lens-insights](http://localhost:8890/admin/lens-insights?topic=OBS-11) · `admin` | 按会话和模型过滤信号，查看四类检测结果与相关步骤。无数据时先核对采集范围和时间窗。 | [lens](../../apps/portal_web/e2e/lens.e2e.ts) |
| OBS-12 | 观测-策略闭环 | P1 | 本地 | [/admin/intelligence](http://localhost:8890/admin/intelligence?topic=OBS-12) · `admin` | 从异常证据仿真护栏、路由评分或调价，送审后核对生效记录。对比前后窗口，登记复核结论，样本不足时暂缓判断。 | [intelligence](../../apps/portal_web/e2e/intelligence.e2e.ts) |
| OPS-01 | 失败分析面板 | P0 | 本地 | [/admin/insights](http://localhost:8890/admin/insights?topic=OPS-01) · `admin` | 按错误和版本查失败请求，沿尝试记录定位异常渠道。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| OPS-02 | 告警中心 | P0 | 联测 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=OPS-02) · `admin` | 安排主备班次，设置级别、静默及渠道。演练后刷新回执，对失败项补发并核验。协议受理不等于值班人已读。 | [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| OPS-03 | 自动诊断与预案 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=OPS-03) · `admin` | 配置异常摘除与回切条件，核对失败次数、恢复观察和升级工单。运行中心仅允许符合条件的重试，基础设施只读。 | [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| OPS-04 | 多活部署 | P0 | 外验 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=OPS-04) · `admin` | 查看服务状态和任务历史。单机验证了副本复制和主从切换，仍需独立可用区演练跨站转移。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| OPS-05 | 弹性伸缩 | P1 | 外验 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=OPS-05) · `admin` | 展开弹性伸缩，核对负载、期望副本、当前副本与采集时间。未接入时不显示模拟负载，须在真实集群验收扩缩容。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| OPS-06 | 发布与回滚 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=OPS-06) · `admin` | 按试用组、灰度、全量顺序核查版本及回读。回退后复查渠道和网关资源，跨集群回滚时限需另验。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts) |
| OPS-07 | 备份演练 | P1 | 本地 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=OPS-07) · `admin` | 打开账本恢复演练，核对备份校验、目标时间点、分录差额和下次到期。未配置恢复报告时显示待接入，历史演练不代表当前备份可用。 | [platform](../../apps/portal_web/e2e/platform.e2e.ts) |
| OPS-08 | 公共状态页 | P1 | 本地 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=OPS-08) · `admin` | 发布事件、维护与恢复通报，公开页面展示近期调用和验真，可用 Atom 订阅。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| POR-01 | Portal 首页 | P0 | 本地 | [/admin/my/overview](http://localhost:8890/admin/my/overview?topic=POR-01) · `demo` | 统一登录后按角色进入工作台，客户从开户、签发到调用逐步检查。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| POR-02 | 概览仪表盘 | P0 | 本地 | [/admin/overview](http://localhost:8890/admin/overview?topic=POR-02) · `admin` | 查看运营汇总、费用与异常趋势，点击日期下钻到明细。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| POR-03 | Playground | P1 | 沙箱 | [/admin/my/overview](http://localhost:8890/admin/my/overview?topic=POR-03) · `demo` | 在试用区选模型和参数，对比返回内容、用量和费用。客户演示使用模拟响应。授权员工可在 Gateway 管理的 Playground 发起个人套餐真实编程请求。 | [playground](../../apps/portal_web/e2e/playground.e2e.ts) |
| POR-04 | 文档中心 | P1 | 本地 | [/admin/my/overview](http://localhost:8890/admin/my/overview?topic=POR-04) · `demo` | 按模型查看命令行、Python 与 Node 示例，令牌只用占位符。 | [playground](../../apps/portal_web/e2e/playground.e2e.ts) |
| POR-05 | 审批流引擎 | P1 | 本地 | [/admin/approvals](http://localhost:8890/admin/approvals?topic=POR-05) · `admin` | 按业务设置一人或两人复核及处理时限。提交后按当时规则执行，申请人不能自批，双人复核要求不同账号。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) |
| POR-06 | 消息中心 | P1 | 联测 | [/admin/my/notifications](http://localhost:8890/admin/my/notifications?topic=POR-06) · `demo` | 配置分级提醒，勾选接收渠道并检查回执。测试接收仅写本地，实际风险任务按设置投递。分别核对站内已读与外发应答。 | [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| POR-07 | 全局命令面板 | P2 | 本地 | [/admin/overview](http://localhost:8890/admin/overview?topic=POR-07) · `admin` | 用 ⌘K 或 Ctrl+K 搜索授权页面、功能编号、模型或令牌。按回车进入首项，结果受权限和已加载记录范围限制。 | [layout](../../apps/portal_web/e2e/layout.e2e.ts) |
| POR-08 | 新手引导与任务清单 | P1 | 本地 | [/admin/my/overview](http://localhost:8890/admin/my/overview?topic=POR-08) · `demo` | 按开户、模型、临时令牌、首次请求和用量记录逐项检查接入。 | [playground](../../apps/portal_web/e2e/playground.e2e.ts) |
| POR-09 | 统一管理后台扩展 | P1 | 本地 | [/admin/gateway](http://localhost:8890/admin/gateway?topic=POR-09) · `admin` | 在统一工作台按角色进入网关、追踪分析和客户管理。先核对菜单权限，再核对资源范围和提交权限。 | [zz-gateway](../../apps/portal_web/e2e/zz-gateway.e2e.ts) |
| FIN-01 | 四级预算 | P0 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=FIN-01) · `admin` | 设置组织、团队、项目及令牌预算，核对自然周期和上级上限。发布后同时检查各层预占与实际扣减。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| FIN-02 | 归属治理 | P1 | 本地 | [/admin/routing](http://localhost:8890/admin/routing?topic=FIN-02) · `admin` | 启用项目归属校验，核查归属率与拒绝样本。缺少归属的内部请求在计费前拒绝，隔离样本保留 24 小时。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) |
| FIN-03 | Showback 报表 | P1 | 本地 | [/admin/cost-report](http://localhost:8890/admin/cost-report?topic=FIN-03) · `lead1` | 选择部门和自然周或月，订阅站内报表。查看最近送达的总额、环比、成本构成、应用排名、异常与建议。取消订阅后删除该份快照。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) |
| FIN-04 | Chargeback 结算 | P2 | 本地 | [/admin/governance](http://localhost:8890/admin/governance?topic=FIN-04) · `admin` | 逐月核对计量、共享分摊、账单和差额调整，导出人民币结算与 FOCUS 对应字段。外部财务系统须复核映射。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| FIN-05 | 共享成本分摊 | P2 | 本地 | [/admin/governance](http://localhost:8890/admin/governance?topic=FIN-05) · `admin` | 在供应商账单内勾选平台运营费。按均摊、固定基点或推理成本分配，独立列入导出。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| FIN-06 | 优化建议引擎 | P1 | 本地 | [/admin/cost-report](http://localhost:8890/admin/cost-report?topic=FIN-06) · `lead1` | 查看高成本应用、闲置令牌与降档试算，结合命中和异常清单核查节省空间。测算不会直接改价或改路由。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) |
| FIN-07 | 预算审批流 | P1 | 本地 | [/admin/departments](http://localhost:8890/admin/departments?topic=FIN-07) · `admin` | 提交预算调整，核对新旧限额和范围。在审批中心按固化的复核人数完成签核，回读预算及生效记录。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) |
| VER-01 | 探针题库管理 | P1 | 本地 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=VER-01) · `admin` | 在五库验真选择题库和题目，修改后交独立人员审题。通过后重新建档，驳回可更正再提交。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| VER-02 | 准入测试流水线 | P1 | 联测 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=VER-02) · `admin` | 对同版本配置独立对照样本与授权基线，建档后派发全量任务。核对 530 题回执再独立复核。演练和个人套餐均不可作为准入证据。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| VER-03 | 持续抽检调度 | P1 | 联测 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=VER-03) · `admin` | 检查每周全量和每日抽检，必要时发起事件抽检。采集异常时核查工单并补录授权证据，跨月及变更版本需重新建档。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| VER-04 | 混入检测 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=VER-04) · `admin` | 查看混入信号和对照结论，对异常发起复核与重测。 | [probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| VER-05 | 处置联动 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=VER-05) · `admin` | 开启验真异常摘除，在预案核对工单与门禁。异常经复核、复测和放行后人工恢复，演练只建演练工单。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| VER-06 | 验真公示页 | P2 | 本地 | [/admin/catalog](http://localhost:8890/admin/catalog?topic=VER-06) · `admin` | 从广场进入服务状态页查看正式结论和最近抽检时间。沙箱不显示通过。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts) |
| VER-07 | 验真基线版本管理 | P1 | 本地 | [/admin/channels](http://localhost:8890/admin/channels?topic=VER-07) · `admin` | 记录独立基线和版本，部署或题库改变后重新核查有效性。 | [probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| OPE-01 | 客户管理 | P2 | 本地 | [/admin/customer-management](http://localhost:8890/admin/customer-management?topic=OPE-01) · `admin` | 按实名与合规结果办理开户，选择客户等级、记录跟进事项及下次联系时间。核查状态和历史操作。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) |
| OPE-02 | 增长工具 | P2 | 沙箱 | [/admin/payments](http://localhost:8890/admin/payments?topic=OPE-02) · `admin` | 创建邀请奖励并核对试用额度，客户领取后检查赠送流水。行为频率和领取限制在内容安全页配置。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-03 | 工单系统 | P1 | 本地 | [/admin/payments](http://localhost:8890/admin/payments?topic=OPE-03) · `admin` | 核对客户工单级别与时限，分派后查看失败调用和验真线索。赔付经独立审批写入赠送余额。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| OPE-04 | 开放平台管理 | P2 | 本地 | [/admin/payments](http://localhost:8890/admin/payments?topic=OPE-04) · `admin` | 绑定应用专用令牌，财务核准分成基点与月额度。按生效期间计费出具报表，不自动转账。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-05 | 经营看板 | P1 | 本地 | [/admin/payments](http://localhost:8890/admin/payments?topic=OPE-05) · `admin` | 选择账期筛选客户留存与渠道损益，登记运营成本，核对客户累计收入、点点估值和毛利计算依据。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| OPE-06 | SLA 赔付自动化 | P2 | 本地 | [/admin/payments](http://localhost:8890/admin/payments?topic=OPE-06) · `admin` | 从工单关联调用计算故障窗口和受影响请求。录入合同单价与封顶金额，复核后入赠额账本，重复窗口会被检查。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| OPE-07 | 套餐售卖与续费运营 | P1 | 沙箱 | [/admin/plans](http://localhost:8890/admin/plans?topic=OPE-07) · `admin` | 配置试用、续费与上下架。客户在账单页核对转正、续期、升级折算、退订和剩余额度。余额套餐实际扣减组织实付余额。经营明细单列净收，模拟套餐不动余额。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) |
| PRX-01 | 链式代理节点管理 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=PRX-01) · `admin` | 打开本地合成实验，创建样本后选择固定虚拟节点，检查状态。实验不连接外部节点。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| PRX-02 | 出口六阶段验证 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=PRX-02) · `admin` | 执行六项核验，逐条查看通过和拒绝原因。使用离线样本，不代表实际网络检测。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| PRX-03 | 账号-IP 亲和绑定 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=PRX-03) · `admin` | 查看本轮无效标识和固定样本归属。故障时停止模拟，不建立真实账号绑定。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| PRX-04 | 代理健康与故障转移 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=PRX-04) · `admin` | 模拟虚拟节点故障与恢复，重做六项核验。失败时拒绝执行，不切换真实链路。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| PRX-05 | 出口审计 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=PRX-05) · `admin` | 展开最近实验记录，核对时间、合成标识和结果，下载本地记录。正式审计另按权限查询。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| SUB-01 | 订阅凭据保险箱 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=SUB-01) · `admin` | 创建无效标识、模拟失效并退役，核查后续使用被拒绝。页面不接收真实订阅凭据。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| SUB-02 | 订阅协议适配器（净室） | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=SUB-02) · `admin` | 模拟固定样本格式不一致并执行核验，检查自动隔离。仅验证本地格式和状态变化。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| SUB-03 | 账号池轮换与会话亲和 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=SUB-03) · `admin` | 核对当前轮次、样本和累计次数。已隔离样本只可退役，实验不轮换真实账号。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| SUB-04 | 配额跟踪与冷却 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=SUB-04) · `admin` | 选择本轮模拟额度，耗尽后检查冷却状态，推进虚拟轮次并重新核验。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| SUB-05 | 风控检测与退役 | P2 | 隔离 | [/admin/runtime](http://localhost:8890/admin/runtime?topic=SUB-05) · `admin` | 模拟拒绝并检查隔离结果，确认无法继续使用后退役，核对废止余量和实验记录。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
