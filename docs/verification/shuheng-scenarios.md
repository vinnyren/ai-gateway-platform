# 枢衡 v1.9 浏览器场景及说明核对

[验证边界](shuheng-completion.md) · [按钮记录](shuheng-full-buttons.md) · [接口记录](shuheng-full-api.md)

## 浏览器回归

Chromium 运行 82 项，全部通过。记录来自最后一轮的 3 个主套件分组及白牌、应急访问两个独立套件。用时包含页面操作和测试准备。

| 序号 | 通过的场景 | 用例 | 用时 |
| ---: | --- | --- | ---: |
| 1 | 客户批次上传、逐行用量、状态、下载和取消不经过门户凭据代理 | [batch.e2e.ts 第 4 行](../../apps/portal_web/e2e/batch.e2e.ts#L4) | 5.1s |
| 2 | 预算核查可刷新、取消、复查并保留未补齐的任务 | [budget-checks.e2e.ts 第 4 行](../../apps/portal_web/e2e/budget-checks.e2e.ts#L4) | 5.8s |
| 3 | 按模型类型配置重排渠道、修改限制并查看调用示例 | [channel-models.e2e.ts 第 4 行](../../apps/portal_web/e2e/channel-models.e2e.ts#L4) | 8.9s |
| 4 | 财务按账日下钻并导出逐笔核对结果 | [closing.e2e.ts 第 4 行](../../apps/portal_web/e2e/closing.e2e.ts#L4) | 1.7s |
| 5 | 月结客户申请开票、登记原票与红票，工单分派及双人审核赠额 | [commerce.e2e.ts 第 16 行](../../apps/portal_web/e2e/commerce.e2e.ts#L16) | 11.1s |
| 6 | 点点套餐货架从限次试用、转正式到按剩余额度退订 | [commerce.e2e.ts 第 73 行](../../apps/portal_web/e2e/commerce.e2e.ts#L73) | 4.1s |
| 7 | 站内月账单订阅保存、预测与七日导出 | [commerce.e2e.ts 第 98 行](../../apps/portal_web/e2e/commerce.e2e.ts#L98) | 3.6s |
| 8 | 合作应用限额复核、结束分成和跨组织试用赠点 | [commerce.e2e.ts 第 114 行](../../apps/portal_web/e2e/commerce.e2e.ts#L114) | 6.8s |
| 9 | 财务驳回发票，客户收到驳回状态 | [commerce.e2e.ts 第 159 行](../../apps/portal_web/e2e/commerce.e2e.ts#L159) | 3.5s |
| 10 | 试运行套餐直接购买、按剩余价值升级、预订降级与同档续订 | [commerce.e2e.ts 第 173 行](../../apps/portal_web/e2e/commerce.e2e.ts#L173) | 6.7s |
| 11 | 概览复制账号、联系手机验证码失败重试与更换、组织模型搜索筛选和复制 | [customer-console.e2e.ts 第 33 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L33) | 3.5s |
| 12 | 注册及企业实名校验、沙箱驳回后重提、证件脱敏与未开户限制 | [customer-console.e2e.ts 第 95 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L95) | 2.3s |
| 13 | 未读通知与余额提醒开关、自定义非法金额和默认值恢复 | [customer-console.e2e.ts 第 130 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L130) | 3.2s |
| 14 | 调用列表空态、缓存及思考 token、套餐、截断、失败与第 51 条翻页 | [customer-console.e2e.ts 第 156 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L156) | 1.7s |
| 15 | 令牌签发、白名单格式与清空、三类限额保存与取消、调用和吊销 | [customer-console.e2e.ts 第 202 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L202) | 6.7s |
| 16 | 添加成员、重复拒绝、角色隔离、停用成员并吊销关联令牌 | [customer-console.e2e.ts 第 272 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L272) | 5.3s |
| 17 | 沙箱充值、回单格式与上传、超余额退款拒绝、原路与对公退款冻结 | [customer-console.e2e.ts 第 323 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L323) | 3.6s |
| 18 | 套餐余额不足、兑换码一次生效、响应丢失后刷新重试和主动再买 | [customer-console.e2e.ts 第 380 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L380) | 4.5s |
| 19 | 后付费组织核对授信、账单金额和 Excel 导出 | [customer-console.e2e.ts 第 435 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L435) | 2.3s |
| 20 | 门户组织、成员、团队、财务预算和版本审计 | [customer-management.e2e.ts 第 5 行](../../apps/portal_web/e2e/customer-management.e2e.ts#L5) | 8.0s |
| 21 | 价格表单能增删等级、外币、阶梯、模型、采购、专属价与校准行 | [detail-controls.e2e.ts 第 4 行](../../apps/portal_web/e2e/detail-controls.e2e.ts#L4) | 2.4s |
| 22 | 组织管理员选择实际普通成员批量停用并检查结果 | [detail-controls.e2e.ts 第 35 行](../../apps/portal_web/e2e/detail-controls.e2e.ts#L35) | 2.1s |
| 23 | 下游客户三层管理、预算与提额、单令牌接入、旧版兼容和窄屏操作 | [downstream.e2e.ts 第 33 行](../../apps/portal_web/e2e/downstream.e2e.ts#L33) | 19.5s |
| 24 | 治理 · 逐组对账、容差、复核、异议、过账和冲正 | [governance.e2e.ts 第 8 行](../../apps/portal_web/e2e/governance.e2e.ts#L8) | 7.9s |
| 25 | 治理 · 历史日汇总缺报阻止分摊，审计员只读 | [governance.e2e.ts 第 82 行](../../apps/portal_web/e2e/governance.e2e.ts#L82) | 950ms |
| 26 | 治理 · 总额相同仍展示两条相反差异并阻止复核 | [governance.e2e.ts 第 101 行](../../apps/portal_web/e2e/governance.e2e.ts#L101) | 2.0s |
| 27 | 治理 · 存储抽检、证据导出、按主体冻结与异人解除 | [governance.e2e.ts 第 131 行](../../apps/portal_web/e2e/governance.e2e.ts#L131) | 5.0s |
| 28 | 签发策略仿真、七日用量、应急回执及复核导出 | [identity.e2e.ts 第 4 行](../../apps/portal_web/e2e/identity.e2e.ts#L4) | 16.7s |
| 29 | 当前设备信任与撤销 | [identity.e2e.ts 第 59 行](../../apps/portal_web/e2e/identity.e2e.ts#L59) | 1.6s |
| 30 | 测试分组的临时凭证须限定模型 | [identity.e2e.ts 第 68 行](../../apps/portal_web/e2e/identity.e2e.ts#L68) | 1.5s |
| 31 | 任务告警按角色认领、静默和恢复提醒 | [incident.e2e.ts 第 4 行](../../apps/portal_web/e2e/incident.e2e.ts#L4) | 2.9s |
| 32 | 维护公告发布、公示与订阅，保留内部依据边界 | [incident.e2e.ts 第 24 行](../../apps/portal_web/e2e/incident.e2e.ts#L24) | 1.8s |
| 33 | 部门令牌调用入库后可按模型、渠道下钻并安全导出 | [insights.e2e.ts 第 4 行](../../apps/portal_web/e2e/insights.e2e.ts#L4) | 7.3s |
| 34 | 智能观测从追踪生成建议，双人审批并回滚，运营只读 | [intelligence.e2e.ts 第 4 行](../../apps/portal_web/e2e/intelligence.e2e.ts#L4) | 7.0s |
| 35 | 客户从注册到调用计费的完整旅程 | [journey.e2e.ts 第 38 行](../../apps/portal_web/e2e/journey.e2e.ts#L38) | 9.8s |
| 36 | 逐一点击运营与内控菜单，核对激活项、页面标题与桌面和手机宽度 | [layout.e2e.ts 第 32 行](../../apps/portal_web/e2e/layout.e2e.ts#L32) | 12.4s |
| 37 | 逐一点击客户管理员菜单，核对窄屏布局和令牌快捷方式 | [layout.e2e.ts 第 48 行](../../apps/portal_web/e2e/layout.e2e.ts#L48) | 3.4s |
| 38 | Lens 追踪导入、时间线、调查证据、发布回滚与评测门禁 | [lens.e2e.ts 第 8 行](../../apps/portal_web/e2e/lens.e2e.ts#L8) | 6.8s |
| 39 | 连接轮换、试跑超时保护、各阶段下发回读与回退 | [model-releases.e2e.ts 第 4 行](../../apps/portal_web/e2e/model-releases.e2e.ts#L4) | 5.0s |
| 40 | 公开模型广场筛选、复制、费用试算、登录入口和第三方许可 | [platform.e2e.ts 第 4 行](../../apps/portal_web/e2e/platform.e2e.ts#L4) | 3.0s |
| 41 | 运行中心按角色查看告警、服务、运行历史和安全重试 | [platform.e2e.ts 第 51 行](../../apps/portal_web/e2e/platform.e2e.ts#L51) | 3.4s |
| 42 | 实验渠道仅导入本机报告，实际型号不同不得显示通过，四个预设不带凭证 | [platform.e2e.ts 第 86 行](../../apps/portal_web/e2e/platform.e2e.ts#L86) | 2.0s |
| 43 | 手机导航可收合、切换功能和直达入口，页面不横向溢出 | [platform.e2e.ts 第 136 行](../../apps/portal_web/e2e/platform.e2e.ts#L136) | 2.4s |
| 44 | 接入向导、临时凭据、文档示例与流式首调清单 | [playground.e2e.ts 第 21 行](../../apps/portal_web/e2e/playground.e2e.ts#L21) | 2.8s |
| 45 | 同题对比、单侧限流、截断响应与错误脱敏 | [playground.e2e.ts 第 88 行](../../apps/portal_web/e2e/playground.e2e.ts#L88) | 5.5s |
| 46 | 直达 Playground 后可停止生成，不标记为首调成功 | [playground.e2e.ts 第 130 行](../../apps/portal_web/e2e/playground.e2e.ts#L130) | 1.3s |
| 47 | 点点试运行按套餐、加量、赠送扣减，按付费批次退款并由客户核对 | [point-wallet.e2e.ts 第 4 行](../../apps/portal_web/e2e/point-wallet.e2e.ts#L4) | 4.9s |
| 48 | 运营在审批草稿配置失败口径和条件倍率，不发布 | [point-wallet.e2e.ts 第 65 行](../../apps/portal_web/e2e/point-wallet.e2e.ts#L65) | 1.6s |
| 49 | 客户管理员设置试运行补点，保存检查、限额与停用 | [point-wallet.e2e.ts 第 80 行](../../apps/portal_web/e2e/point-wallet.e2e.ts#L80) | 1.9s |
| 50 | 模型验真按渠道建档，演练五库异常和复测，导出脱敏证据 | [probes.e2e.ts 第 18 行](../../apps/portal_web/e2e/probes.e2e.ts#L18) | 5.6s |
| 51 | 导入独立基准与授权采样，按任务提交，限额后复核并复测 | [probes.e2e.ts 第 48 行](../../apps/portal_web/e2e/probes.e2e.ts#L48) | 4.5s |
| 52 | 演练链接直达异常档案，切换渠道时隔离记录 | [probes.e2e.ts 第 73 行](../../apps/portal_web/e2e/probes.e2e.ts#L73) | 1.8s |
| 53 | 网关配置仿真、双人审批、路由分组、降级、缓存和预算发布，移动端恢复，审计员只读 | [routing.e2e.ts 第 4 行](../../apps/portal_web/e2e/routing.e2e.ts#L4) | 28.3s |
| 54 | 内控建立部门树、调上级、管理员任免、项目与令牌、员工调岗停启 | [staff-control.e2e.ts 第 19 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L19) | 14.7s |
| 55 | 内控审批中心分离申请与审批，调整和取消预算，关停与恢复内容留存 | [staff-control.e2e.ts 第 122 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L122) | 11.2s |
| 56 | 成本分摊，月份、部门和七种分组，下载真实 CSV | [staff-control.e2e.ts 第 167 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L167) | 3.7s |
| 57 | 内容调阅由第二名合规人员审批，申请人读取加密测试内容 | [staff-control.e2e.ts 第 189 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L189) | 4.3s |
| 58 | 财务核对回单与实收，复核入账、拒绝重复转账和退款、登记对公退款 | [staff-money.e2e.ts 第 4 行](../../apps/portal_web/e2e/staff-money.e2e.ts#L4) | 21.2s |
| 59 | 财务调整单日充值和退款上限，校验后恢复原值 | [staff-money.e2e.ts 第 61 行](../../apps/portal_web/e2e/staff-money.e2e.ts#L61) | 2.5s |
| 60 | 月结账单导出、全局宽限、单笔宽限、审批核销和查询已结清 | [staff-money.e2e.ts 第 84 行](../../apps/portal_web/e2e/staff-money.e2e.ts#L84) | 7.4s |
| 61 | 运营申请兑换码，财务复核，一次性 CSV 导出和取消 | [staff-money.e2e.ts 第 129 行](../../apps/portal_web/e2e/staff-money.e2e.ts#L129) | 5.2s |
| 62 | 合规签核更新、撤销自动关停、补签和主动开关开户 | [staff-organizations.e2e.ts 第 4 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L4) | 4.5s |
| 63 | 实名查看与人工审核、运营开户、改价格等级、授信、冻结和审批解冻 | [staff-organizations.e2e.ts 第 50 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L50) | 12.1s |
| 64 | 客户详情各标签、成员停用、令牌限额、调账和余额核对 | [staff-organizations.e2e.ts 第 122 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L122) | 7.3s |
| 65 | 内容安全阈值、违规筛选、敏感词增删、短信黑名单和邮件记录 | [staff-organizations.e2e.ts 第 168 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L168) | 7.0s |
| 66 | 运营发布价目，财务审批后试算、上架模型、编辑与隐藏 | [staff-products.e2e.ts 第 4 行](../../apps/portal_web/e2e/staff-products.e2e.ts#L4) | 8.5s |
| 67 | 套餐经撤回、驳回、发布后下架，显示已下架开关有效 | [staff-products.e2e.ts 第 99 行](../../apps/portal_web/e2e/staff-products.e2e.ts#L99) | 13.9s |
| 68 | 渠道创建、筛选、编辑、写入凭证、健康、停启与归档 | [staff-products.e2e.ts 第 145 行](../../apps/portal_web/e2e/staff-products.e2e.ts#L145) | 7.9s |
| 69 | 自定义角色创建、编辑、授权与回收、账号停启、只读审计员和角色删除 | [staff-system.e2e.ts 第 4 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L4) | 10.3s |
| 70 | accounts 按账号搜索，首尾页、上下页和页码切换 | [staff-system.e2e.ts 第 106 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L106) | 2.2s |
| 71 | employees 按账号搜索，首尾页、上下页和页码切换 | [staff-system.e2e.ts 第 106 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L106) | 2.3s |
| 72 | 审计日志按全字段检索、翻页、查详情和校验完整性 | [staff-system.e2e.ts 第 127 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L127) | 1.7s |
| 73 | 财务账号不能直达账号管理或员工管理，权限提示不触发受限查询，退出后需重新登录 | [staff-system.e2e.ts 第 161 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L161) | 1.4s |
| 74 | 统一入口按角色展示菜单，旧书签重新验权 | [workspace.e2e.ts 第 4 行](../../apps/portal_web/e2e/workspace.e2e.ts#L4) | 1.2s |
| 75 | 集成管理仅管理员可改规则，刷新持久化，审计员只读 | [workspace.e2e.ts 第 22 行](../../apps/portal_web/e2e/workspace.e2e.ts#L22) | 3.1s |
| 76 | 概览刷新并按指标下钻，键盘搜索只跳到授权页面 | [workspace.e2e.ts 第 50 行](../../apps/portal_web/e2e/workspace.e2e.ts#L50) | 2.1s |
| 77 | 网关目录和受控发布，护栏试检，工具、代理和透传 | [zz-gateway.e2e.ts 第 4 行](../../apps/portal_web/e2e/zz-gateway.e2e.ts#L4) | 5.7s |
| 78 | 项目密钥和组织洞察，按证据发布信号护栏 | [zz-gateway.e2e.ts 第 60 行](../../apps/portal_web/e2e/zz-gateway.e2e.ts#L60) | 4.6s |
| 79 | 客户目录翻页、名称检索、实名后开户和团队日志策略 | [zzz-customer-directory.e2e.ts 第 4 行](../../apps/portal_web/e2e/zzz-customer-directory.e2e.ts#L4) | 2.2s |
| 80 | 上架资料、成员、真实准入检查、撤回、驳回、双人发布与下架 | [zzzz-product.e2e.ts 第 4 行](../../apps/portal_web/e2e/zzzz-product.e2e.ts#L4) | 8.2s |
| 81 | 白牌品牌色、链接、员工后台、内控关闭和留存状态 | [brand.white.ts 第 4 行](../../apps/portal_web/e2e/brand.white.ts#L4) | 8.9s |
| 82 | 隔离身份源：管理员预登记、远程下线、应急双人申请、复核和收回 | [session.recovery.ts 第 4 行](../../apps/portal_web/e2e/session.recovery.ts#L4) | 22.3s |

## 本机演示核对

在普通构建上[逐页展开帮助](../../apps/portal_web/e2e/check-demo.mjs)，比较功能编号、名称、说明与实际页面。合计 36 个入口，164 条说明。本表仅验证说明可见。

| 演示账号 | 入口 | 核对通过 |
| --- | --- | ---: |
| admin | [/admin/gateway](http://localhost:8890/admin/gateway) | 12 / 12 |
| admin | [/admin/insights](http://localhost:8890/admin/insights) | 7 / 7 |
| admin | [/admin/routing](http://localhost:8890/admin/routing) | 17 / 17 |
| admin | [/admin/channels](http://localhost:8890/admin/channels) | 17 / 17 |
| demo | [/admin/my/overview](http://localhost:8890/admin/my/overview) | 5 / 5 |
| admin | [/admin/catalog](http://localhost:8890/admin/catalog) | 5 / 5 |
| admin | [/admin/price-books](http://localhost:8890/admin/price-books) | 8 / 8 |
| admin | [/admin/customer-management](http://localhost:8890/admin/customer-management) | 8 / 8 |
| admin | [/admin/system/accounts](http://localhost:8890/admin/system/accounts) | 3 / 3 |
| admin | [/admin/system/roles](http://localhost:8890/admin/system/roles) | 2 / 2 |
| admin | [/admin/key-policies](http://localhost:8890/admin/key-policies) | 2 / 2 |
| demo | [/admin/my/members](http://localhost:8890/admin/my/members) | 1 / 1 |
| admin | [/admin/departments](http://localhost:8890/admin/departments) | 4 / 4 |
| admin | [/admin/kyc](http://localhost:8890/admin/kyc) | 1 / 1 |
| demo | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) | 7 / 7 |
| demo | [/admin/my/usage](http://localhost:8890/admin/my/usage) | 2 / 2 |
| admin | [/admin/statements](http://localhost:8890/admin/statements) | 3 / 3 |
| demo | [/admin/my/billing](http://localhost:8890/admin/my/billing) | 4 / 4 |
| admin | [/admin/governance](http://localhost:8890/admin/governance) | 7 / 7 |
| admin | [/admin/overview](http://localhost:8890/admin/overview) | 3 / 3 |
| admin | [/admin/customer-orgs](http://localhost:8890/admin/customer-orgs) | 3 / 3 |
| admin | [/admin/payments](http://localhost:8890/admin/payments) | 7 / 7 |
| admin | [/admin/refunds](http://localhost:8890/admin/refunds) | 1 / 1 |
| admin | [/admin/redeem](http://localhost:8890/admin/redeem) | 1 / 1 |
| admin | [/admin/plans](http://localhost:8890/admin/plans) | 3 / 3 |
| compliance | [/admin/content-access](http://localhost:8890/admin/content-access) | 1 / 1 |
| admin | [/admin/moderation](http://localhost:8890/admin/moderation) | 2 / 2 |
| admin | [/admin/compliance](http://localhost:8890/admin/compliance) | 1 / 1 |
| admin | [/admin/intelligence](http://localhost:8890/admin/intelligence) | 4 / 4 |
| admin | [/admin/system/audit](http://localhost:8890/admin/system/audit) | 2 / 2 |
| admin | [/admin/lens](http://localhost:8890/admin/lens) | 2 / 2 |
| admin | [/admin/lens-insights](http://localhost:8890/admin/lens-insights) | 1 / 1 |
| admin | [/admin/runtime](http://localhost:8890/admin/runtime) | 15 / 15 |
| admin | [/admin/approvals](http://localhost:8890/admin/approvals) | 1 / 1 |
| demo | [/admin/my/notifications](http://localhost:8890/admin/my/notifications) | 1 / 1 |
| lead1 | [/admin/cost-report](http://localhost:8890/admin/cost-report) | 1 / 1 |
