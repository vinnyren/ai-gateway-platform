# 枢衡 v1.9 流程与验收场景

[原始验收条件](../proposals/shuheng-v1.9/matrix.md#验收用例) · [实际浏览器场景](shuheng-scenarios.md) · [逐项核对](shuheng-delta.md)

每行列出对应业务路径、核查方法和仍需外部证据的条件。同一用例可关联多条路径。实际操作次数、传播时延、集群故障切换与第三方送达不能从测试文件数量推断。

## 23 条流程

| 流程 | 检查重点 | 浏览器用例 |
| --- | --- | --- |
| F01 租户/客户入驻与开户 | 从注册到开户签发，拒绝越权并核查角色。实名使用演示核验。 | [journey](../../apps/portal_web/e2e/journey.e2e.ts)、[identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| F02 API 密钥全生命周期 | 双钥宽限、立即回收、临时令牌及一键换发。在多副本上另测传播时间。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts)、[customer-console](../../apps/portal_web/e2e/customer-console.e2e.ts) |
| F03 模型渠道接入与上线（含验真准入） | 区分渠道发布与商品发布。向量渠道试跑后异人放行，套餐端点不匹配时拦截。正式对话准入不接受演练。 | [model-releases](../../apps/portal_web/e2e/model-releases.e2e.ts)、[supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) |
| F04 单次 API 调用全链路（主流程） | 预检、签发、调用、计量和账单。真实模型的断流与长上下文仍需联试。 | [protocol](../../apps/portal_web/e2e/protocol.e2e.ts)、[journey](../../apps/portal_web/e2e/journey.e2e.ts) |
| F05 智能路由与故障转移 | 核对重试条件、冷却观察和回切工单。单机不能证明多站点恢复时限。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts)、[alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| F06 计量计费与账务扣费 | 复核报价版本、预占与正式扣费，核对用量和账本差异。缺成本的样本不得作为零成本。 | [point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts)、[closing](../../apps/portal_web/e2e/closing.e2e.ts) |
| F07 充值与支付入账（对外运营） | 模拟丢单、重复回调、主动查单、冻结和退款，核对支付与账务记录。 | [sandbox-payments](../../apps/portal_web/e2e/sandbox-payments.e2e.ts)、[staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) |
| F08 定价策略变更与灰度发布 | 旧价回放、客户灰度、独立复核并回退。全节点秒级生效需集群验证。 | [point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts)、[staff-products](../../apps/portal_web/e2e/staff-products.e2e.ts) |
| F09 用量预警与自动停服/恢复 | 验证分级提醒、已读状态和令牌上限。邮件与短信按本地回执验收。 | [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts)、[customer-console](../../apps/portal_web/e2e/customer-console.e2e.ts) |
| F10 渠道对账与上游结算 | 逐笔差异、冻结记录、共享成本与导出。供应商银行划款和外部账单确认不在本地执行。 | [closing](../../apps/portal_web/e2e/closing.e2e.ts)、[governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| F11 安全事件处置（密钥泄露/攻击/内容违规） | 覆盖令牌泄露、违规冻结、换发与人工复核。隔离环境不对真实客户执行处置。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts)、[staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) |
| F12 故障告警与应急响应（平台自身） | 覆盖任务重试、值班、维护通告及回执。本地恢复报告来自独立数据库。 | [incident](../../apps/portal_web/e2e/incident.e2e.ts)、[platform](../../apps/portal_web/e2e/platform.e2e.ts)、[alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) |
| F13 模型持续抽检与验真仲裁 | 审题驳回再提交，抽检、异常处置及赔付测算。正式模型身份以外部验真为准。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts)、[probes](../../apps/portal_web/e2e/probes.e2e.ts) |
| F14 内部预算分配与月度分摊（showback→chargeback） | 预算、按部门订阅、周月分析及差额导出。财务系统过账和回执由目标系统核验。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts)、[governance](../../apps/portal_web/e2e/governance.e2e.ts) |
| F15 日志回溯与数据导出取证 | 脱敏时间线、审批留痕、受控查看和加密下载。无归属的历史追踪须重新导入。 | [lens](../../apps/portal_web/e2e/lens.e2e.ts)、[staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) |
| F16 用户权限变更与离职回收 | 目录增量、调岗、账号和密钥回收。真实联合目录的失败恢复及远程全局登出须联试。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts)、[identity](../../apps/portal_web/e2e/identity.e2e.ts) |
| F17 点点充值与换算结算 | 检查实付、赠送、过期和换算版本。实际购点支付继续走沙箱。 | [point-wallet](../../apps/portal_web/e2e/point-wallet.e2e.ts)、[point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts) |
| F18 Coding Plan 套餐购买、额度扣减与超套兜底 | 检查试用转正、续期、升降级与退订。套餐下架后的迁移须按清单确认。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts)、[point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts) |
| F19 组合模型上架与计费 | 核对组件顺序、毛利试算、灰度、撤回、批准和下架。组合执行限非流式文本。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts)、[point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts) |
| F20 成本感知路由决策与预算联动 | 检查成本、质量门槛、预算降档及决策记录。正式策略仍需人工复核。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts)、[insights](../../apps/portal_web/e2e/insights.e2e.ts) |
| F21 订阅账号导入与验证绑定 | 只使用无效合成标识检查授权与隔离，未导入真实账号。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| F22 链式代理建立与出口验证 | 核验固定离线样本、异常阻断与审计记录，未建立真实链路。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |
| F23 订阅调用与风控冷却 | 模拟耗尽、冷却、拒绝与退役，未接入真实订阅。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) |

## 43 个业务验收目标

| 目标 | 原关联流程 | 本机证据的适用范围 | 浏览器与代码测试 |
| --- | --- | --- | --- |
| TC-DEV-01 SSO 首登与角色落地 | F01 | 角色落点、菜单及首调清单。正式 IdP 自动授权另验。 | [workspace](../../apps/portal_web/e2e/workspace.e2e.ts) · [console_rbac](../../apps/portal_api/tests/test_console_rbac.py) |
| TC-DEV-02 5 分钟首次成功调用 | F04 | 本地流式首调、用量和清单。未对真实新用户做五分钟计时。 | [playground](../../apps/portal_web/e2e/playground.e2e.ts) · [inference_contract](../../packages/gateway_ext/tests/test_inference_contract.py) |
| TC-DEV-03 测试/生产环境隔离 | F02 | 环境维度的预算及限额共享校验，组织实际钱包仍共享。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) · [customer_management](../../apps/portal_api/tests/test_customer_management.py) |
| TC-DEV-04 告警到根因 ≤3 点击 | F04、F12 | 瀑布、失败号及重试说明。告警到根因的三次点击上限未作全分支计数。 | [insights](../../apps/portal_web/e2e/insights.e2e.ts) · [trace](../../packages/gateway_ext/tests/test_trace.py) |
| TC-DEV-05 双 Key 平滑轮换 | F02 | 宽限、过期与恢复检查。节点传播时间另验。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) · [identity_rotation](../../apps/portal_api/tests/test_identity_rotation.py) |
| TC-DEV-06 泄露一键吊销 | F02 | 近期用量、吊销回读、紧急换发。全节点五秒指标另验。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) · [identity_review](../../apps/portal_api/tests/test_identity_review.py) |
| TC-ORG-01 四级组织与权限可见性 | F01 | 选择部门、项目和令牌时校验范围及角色越权。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) · [console_rbac](../../apps/portal_api/tests/test_console_rbac.py) |
| TC-ORG-02 预算硬拦截与分级预警 | F09、F14 | 同时预占多层预算，检查限额和周期。调额传播时限另验。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) · [admission_hierarchy](../../packages/gateway_ext/tests/test_admission_hierarchy.py) |
| TC-ORG-03 预算调整审批闭环 | F14 | 拒绝、复核人数、差异和生效检查。跨实例时限另验。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) · [budget_approval](../../apps/portal_api/tests/test_budget_approval.py) |
| TC-ORG-04 安全策略仿真与回滚 | F11 | 服务端校验试验人、参数和版本。历史统计按标签比对，不重放客户原文。 | [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) · [moderation_api](../../apps/portal_api/tests/test_moderation_api.py) |
| TC-ORG-05 成本周报与数字下钻 | F14 | 检查部门周月报、订阅、续期去重、取消及明细导出。未为所有金额路径验证三层点击上限。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) · [cost_report](../../apps/portal_api/tests/test_cost_report.py) |
| TC-ORG-06 离职联动回收 | F16 | 受信目录增量与离职断权，真实企业目录仍需验证。 | [staff-control](../../apps/portal_web/e2e/staff-control.e2e.ts) · [directory_delta](../../apps/portal_api/tests/test_directory_delta.py) |
| TC-PTS-01 换算规则叠加与舍入 | F06、F17 | 点数换算和舍入使用本地规则与合成账务。 | [point-wallet](../../apps/portal_web/e2e/point-wallet.e2e.ts) · [points](../../packages/domain/tests/test_points.py) |
| TC-PTS-02 套餐额度扣减与超套兜底 | F18 | 套餐额度预占、结算、用尽与退订测试使用演示余额。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) · [plan_settlement](../../apps/portal_worker/tests/test_plan_settlement.py) |
| TC-PTS-03 组合模型分摊对账 | F19 | 试算降级与分摊，白盒检查组合执行和部分失败。限非流式文本。 | [zzzz-product](../../apps/portal_web/e2e/zzzz-product.e2e.ts) · [bundles](../../packages/gateway_ext/tests/test_bundles.py) |
| TC-PTS-04 成本路由选低本渠道 | F05、F20 | 观察价格、成本与质量候选，缺报价不能用作低价依据。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) · [cost_routing](../../packages/gateway_ext/tests/test_cost_routing.py) |
| TC-PTS-05 预算吃紧自动降档 | F20 | 检查预算降档、人工放量和恢复依据。外部告警送达另验。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) · [cost_routing](../../packages/gateway_ext/tests/test_cost_routing.py) |
| TC-PTS-06 规则仿真与影子灰度 | F08、F20 | 检查仿真、影子、送审和回退，生产流量表现另验。 | [routing](../../apps/portal_web/e2e/routing.e2e.ts) · [routing_policy](../../apps/portal_api/tests/test_routing_policy.py) |
| TC-SEC-01 内容策略仿真门禁 | F11 | 掩码、双向审核、分段输出及无试验拒绝。外审服务需另验。 | [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) · [moderation_gate](../../packages/gateway_ext/tests/test_moderation_gate.py) |
| TC-SEC-02 三层关联取证检索 | F15 | 查看脱敏会话与步骤、隔离证据，外部埋点仍需联调。 | [lens](../../apps/portal_web/e2e/lens.e2e.ts) · [lens](../../apps/portal_api/tests/test_lens.py) |
| TC-SEC-03 取证导出审批与留痕 | F15 | 申请、独立审批、限时单次加密导出和跨域拒绝。 | [lens](../../apps/portal_web/e2e/lens.e2e.ts) · [lens](../../apps/portal_api/tests/test_lens.py) |
| TC-SEC-04 安全事件一键遏制 | F11 | 紧急换发与回收、违规冻结及审计。真实通知渠道另验。 | [identity](../../apps/portal_web/e2e/identity.e2e.ts) · [identity_rotation](../../apps/portal_api/tests/test_identity_rotation.py) |
| TC-SEC-05 合规台账与留存举证 | F15 | 期限矩阵、签核与取证。保全与销毁权限留在受控后台。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) · [retention_matrix](../../apps/portal_api/tests/test_retention_matrix.py) |
| TC-SEC-06 权限前后端一致性 | F16 | 前后端权限、越权拒绝和只读操作。控件可能按权限隐藏。 | [staff-system](../../apps/portal_web/e2e/staff-system.e2e.ts) · [console_rbac](../../apps/portal_api/tests/test_console_rbac.py) |
| TC-FIN-01 充值掉单补单与幂等 | F07、F17 | 沙箱模拟丢单、补账、重复回调及对账。 | [sandbox-payments](../../apps/portal_web/e2e/sandbox-payments.e2e.ts) · [payment_integrity](../../apps/portal_api/tests/test_payment_integrity.py) |
| TC-FIN-02 账单订阅与自助导出 | F06 | 订阅与导出、账单与发票勾稽。真实税务与信件送达另验。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) · [commerce](../../apps/portal_api/tests/test_commerce.py) |
| TC-FIN-03 三方对账差异处理 | F06、F10 | 逐笔核对和差异冻结。真实上游争议和结清另验。 | [closing](../../apps/portal_web/e2e/closing.e2e.ts) · [governance](../../apps/portal_api/tests/test_governance.py) |
| TC-FIN-04 归属隔离与结算门槛 | F14 | 项目归属隔离、分摊和差额阻断，财务系统回执另验。 | [governance](../../apps/portal_web/e2e/governance.e2e.ts) · [admission_hierarchy](../../packages/gateway_ext/tests/test_admission_hierarchy.py) |
| TC-FIN-05 争议调账双人复核 | F06 | 单人自批拒绝和调账留痕，演练无真实冲账。 | [staff-organizations](../../apps/portal_web/e2e/staff-organizations.e2e.ts) · [ledger_api](../../apps/portal_api/tests/test_ledger_api.py) |
| TC-FIN-06 后付费授信与逾期分级停服（首发新增） | F09 | 授信、逾期、还款恢复使用模拟账期。 | [staff-money](../../apps/portal_web/e2e/staff-money.e2e.ts) · [credit_api](../../apps/portal_api/tests/test_credit_api.py) |
| TC-OPS-01 渠道准入门禁与双轨校验 | F03 | 套餐端点拦截、试跑与独立放行。真实对话验真另验。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) · [supply_control](../../apps/portal_api/tests/test_supply_control.py) |
| TC-OPS-02 定价灰度与回滚 | F08 | 灰度范围、审批和原版本回退。五秒传播上限须外验。 | [point-gateway](../../apps/portal_web/e2e/point-gateway.e2e.ts) · [point_release](../../apps/portal_api/tests/test_point_release.py) |
| TC-OPS-03 熔断转移与假恢复处置 | F05、F12 | 摘除、恢复、二次故障交人工。十秒上限须实测。 | [alert-dispatch](../../apps/portal_web/e2e/alert-dispatch.e2e.ts) · [alert_dispatch](../../apps/portal_api/tests/test_alert_dispatch.py) |
| TC-OPS-04 上游余额预警与调价提案 | F03 | 余量与价格快照、调速、提案送审撤回。正式采集器另验。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) · [supply_control](../../apps/portal_api/tests/test_supply_control.py) |
| TC-OPS-05 抽检失败处置与恢复 | F03、F13 | 过期试跑、独立准入与失败后阻断。正式基线来源需核验。 | [supply-control](../../apps/portal_web/e2e/supply-control.e2e.ts) · [supply_control](../../apps/portal_api/tests/test_supply_control.py) |
| TC-OPS-06 渠道级损益核算 | F10 | 经营视图分列套餐、按量和估值，缺成本时不计算毛利。 | [commerce](../../apps/portal_web/e2e/commerce.e2e.ts) · [commerce](../../apps/portal_api/tests/test_commerce.py) |
| TC-SUB-01 账号导入验证绑定 | F21 | 仅模拟授权与无效标识，不导入真实账号。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) · [offline_lab](../../apps/portal_api/tests/test_offline_lab.py) |
| TC-SUB-02 出口验证与复检 | F22 | 六项离线检查及拒绝。未验证真实网络。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) · [offline_lab](../../apps/portal_api/tests/test_offline_lab.py) |
| TC-SUB-03 风控冷却与轮换 | F23 | 仅检查合成额度、暂停和退役，不使用真实订阅。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) · [offline_lab](../../apps/portal_api/tests/test_offline_lab.py) |
| TC-SUB-04 隔离与许可审计 | F21、F23 | 检查实验边界、拒绝和记录。生产隔离与许可复核另验。 | [offline-lab](../../apps/portal_web/e2e/offline-lab.e2e.ts) · [experiment](../../packages/gateway_ext/tests/test_experiment.py) |
| TC-CUS-01 客户层级与归因（无 5/5/5 限制） | F01、F02、F04 | 层级归属、别名和越权拒绝。受限于已配置的底层版本。 | [downstream](../../apps/portal_web/e2e/downstream.e2e.ts) · [downstream](../../apps/portal_api/tests/test_downstream.py) |
| TC-CUS-02 客户预算与 webhook | F06、F09 | 预算、费率及导出。签名回调使用本地接收端。 | [customer-management](../../apps/portal_web/e2e/customer-management.e2e.ts) · [customer_management](../../apps/portal_api/tests/test_customer_management.py) |
| TC-LEN-01 信号到策略闭环 | F11、F12、F15 | 信号建议、独立审批、效果复核和回滚。 | [intelligence](../../apps/portal_web/e2e/intelligence.e2e.ts) · [intelligence](../../apps/portal_api/tests/test_intelligence.py) |
