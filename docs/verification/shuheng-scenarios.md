# 枢衡 v1.9 浏览器回归

[验证范围](shuheng-completion.md) · [按钮记录](shuheng-full-buttons.md) · [接口记录](shuheng-full-api.md) · [设计目标映射](shuheng-flows.md)

## 104 个场景

本机 Chrome 使用简体中文和上海时区，业务版分 5 组独立数据库运行，另跑白牌和应急登录。下列用时包含准备和断言，不能作为网关性能指标。每个分组均关闭自动重试。

| 序号 | 通过的场景 | 测试文件 | 用时 |
| ---: | --- | --- | ---: |
| 1 | 值班主备按多渠道接收演练消息并核验回执 | [alert-dispatch.e2e.ts 第 10 行](../../apps/portal_web/e2e/alert-dispatch.e2e.ts#L10) | 4.0s |
| 2 | 客户分级提醒、钱包风险、测试回执、已读统计与单钥曲线 | [alert-dispatch.e2e.ts 第 31 行](../../apps/portal_web/e2e/alert-dispatch.e2e.ts#L31) | 3.9s |
| 3 | 渠道临期工单与超时自动摘除、人工恢复 | [alert-dispatch.e2e.ts 第 63 行](../../apps/portal_web/e2e/alert-dispatch.e2e.ts#L63) | 4.7s |
| 4 | 客户批次上传、逐行用量、状态、下载和取消不经过门户凭据代理 | [batch.e2e.ts 第 4 行](../../apps/portal_web/e2e/batch.e2e.ts#L4) | 6.5s |
| 5 | 预算核查可刷新、取消、复查并保留未补齐的任务 | [budget-checks.e2e.ts 第 4 行](../../apps/portal_web/e2e/budget-checks.e2e.ts#L4) | 2.0s |
| 6 | 按模型类型配置重排渠道、修改限制并查看调用示例 | [channel-models.e2e.ts 第 4 行](../../apps/portal_web/e2e/channel-models.e2e.ts#L4) | 4.0s |
| 7 | 建立图片和音频渠道，核对计量上限和客户端示例后归档 | [channel-models.e2e.ts 第 35 行](../../apps/portal_web/e2e/channel-models.e2e.ts#L35) | 4.0s |
| 8 | 财务按账日下钻并导出逐笔核对结果 | [closing.e2e.ts 第 4 行](../../apps/portal_web/e2e/closing.e2e.ts#L4) | 1.0s |
| 9 | 月结客户申请开票、登记原票与红票，工单分派及双人审核赠额 | [commerce.e2e.ts 第 16 行](../../apps/portal_web/e2e/commerce.e2e.ts#L16) | 10.1s |
| 10 | 点点套餐货架从限次试用、转正式到按剩余额度退订 | [commerce.e2e.ts 第 73 行](../../apps/portal_web/e2e/commerce.e2e.ts#L73) | 4.3s |
| 11 | 站内月账单订阅保存、预测与七日导出 | [commerce.e2e.ts 第 107 行](../../apps/portal_web/e2e/commerce.e2e.ts#L107) | 4.2s |
| 12 | 合作应用限额复核、结束分成和跨组织试用赠点 | [commerce.e2e.ts 第 131 行](../../apps/portal_web/e2e/commerce.e2e.ts#L131) | 9.3s |
| 13 | 财务驳回发票，客户收到驳回状态 | [commerce.e2e.ts 第 185 行](../../apps/portal_web/e2e/commerce.e2e.ts#L185) | 4.0s |
| 14 | 试运行套餐直接购买、按剩余价值升级、预订降级与同档续订 | [commerce.e2e.ts 第 199 行](../../apps/portal_web/e2e/commerce.e2e.ts#L199) | 8.6s |
| 15 | 经营总览按账期查看渠道损益，审核角色不能修改费用 | [commerce.e2e.ts 第 231 行](../../apps/portal_web/e2e/commerce.e2e.ts#L231) | 2.1s |
| 16 | 概览复制账号、联系手机验证码失败重试与更换、组织模型搜索筛选和复制 | [customer-console.e2e.ts 第 33 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L33) | 4.0s |
| 17 | 注册及企业实名校验、沙箱驳回后重提、证件脱敏与未开户限制 | [customer-console.e2e.ts 第 95 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L95) | 2.6s |
| 18 | 未读通知与余额提醒开关、自定义非法金额和默认值恢复 | [customer-console.e2e.ts 第 130 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L130) | 3.6s |
| 19 | 调用列表空态、缓存及思考 token、套餐、截断、失败与第 51 条翻页 | [customer-console.e2e.ts 第 156 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L156) | 2.2s |
| 20 | 令牌签发、白名单格式与清空、三类限额保存与取消、调用和吊销 | [customer-console.e2e.ts 第 202 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L202) | 7.3s |
| 21 | 添加成员、重复拒绝、角色隔离、停用成员并吊销关联令牌 | [customer-console.e2e.ts 第 272 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L272) | 5.4s |
| 22 | 沙箱充值、回单格式与上传、超余额退款拒绝、原路与对公退款冻结 | [customer-console.e2e.ts 第 323 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L323) | 4.3s |
| 23 | 套餐余额不足、兑换码一次生效、响应丢失后刷新重试和主动再买 | [customer-console.e2e.ts 第 380 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L380) | 4.3s |
| 24 | 后付费组织核对授信、账单金额和 Excel 导出 | [customer-console.e2e.ts 第 435 行](../../apps/portal_web/e2e/customer-console.e2e.ts#L435) | 2.0s |
| 25 | 门户组织、成员、团队、财务预算和版本审计 | [customer-management.e2e.ts 第 5 行](../../apps/portal_web/e2e/customer-management.e2e.ts#L5) | 12.0s |
| 26 | 价格表单能增删等级、外币、阶梯、模型、采购、专属价与校准行 | [detail-controls.e2e.ts 第 4 行](../../apps/portal_web/e2e/detail-controls.e2e.ts#L4) | 2.6s |
| 27 | 组织管理员选择实际普通成员批量停用并检查结果 | [detail-controls.e2e.ts 第 35 行](../../apps/portal_web/e2e/detail-controls.e2e.ts#L35) | 2.3s |
| 28 | 下游客户三层管理、预算与提额、单令牌接入、旧版兼容和窄屏操作 | [downstream.e2e.ts 第 33 行](../../apps/portal_web/e2e/downstream.e2e.ts#L33) | 19.6s |
| 29 | 治理 · 逐组对账、容差、复核、异议、过账和冲正 | [governance.e2e.ts 第 8 行](../../apps/portal_web/e2e/governance.e2e.ts#L8) | 7.7s |
| 30 | 治理 · 历史日汇总缺报阻止分摊，审计员只读 | [governance.e2e.ts 第 85 行](../../apps/portal_web/e2e/governance.e2e.ts#L85) | 1.1s |
| 31 | 治理 · 总额相同仍展示两条相反差异并阻止复核 | [governance.e2e.ts 第 104 行](../../apps/portal_web/e2e/governance.e2e.ts#L104) | 2.5s |
| 32 | 治理 · 存储抽检、证据导出、按主体冻结与异人解除 | [governance.e2e.ts 第 134 行](../../apps/portal_web/e2e/governance.e2e.ts#L134) | 4.8s |
| 33 | 六类留存计划双人退回再批及证据下载 | [governance.e2e.ts 第 178 行](../../apps/portal_web/e2e/governance.e2e.ts#L178) | 5.1s |
| 34 | 签发策略仿真、七日用量、应急回执及复核导出 | [identity.e2e.ts 第 4 行](../../apps/portal_web/e2e/identity.e2e.ts#L4) | 8.0s |
| 35 | 当前设备信任与撤销 | [identity.e2e.ts 第 69 行](../../apps/portal_web/e2e/identity.e2e.ts#L69) | 1.6s |
| 36 | 测试分组的临时凭证须限定模型 | [identity.e2e.ts 第 78 行](../../apps/portal_web/e2e/identity.e2e.ts#L78) | 2.1s |
| 37 | 任务告警按角色认领、静默和恢复提醒 | [incident.e2e.ts 第 4 行](../../apps/portal_web/e2e/incident.e2e.ts#L4) | 3.1s |
| 38 | 维护公告发布、公示与订阅，保留内部依据边界 | [incident.e2e.ts 第 24 行](../../apps/portal_web/e2e/incident.e2e.ts#L24) | 1.8s |
| 39 | 部门令牌调用入库后可按模型、渠道下钻并安全导出 | [insights.e2e.ts 第 4 行](../../apps/portal_web/e2e/insights.e2e.ts#L4) | 9.0s |
| 40 | 智能观测从追踪生成建议，双人审批并回滚，运营只读 | [intelligence.e2e.ts 第 4 行](../../apps/portal_web/e2e/intelligence.e2e.ts#L4) | 10.3s |
| 41 | 按量计费异常可校验结算覆盖，在不改变价目的情况下撤回调价建议 | [intelligence.e2e.ts 第 79 行](../../apps/portal_web/e2e/intelligence.e2e.ts#L79) | 3.1s |
| 42 | 客户从注册到调用计费的完整旅程 | [journey.e2e.ts 第 38 行](../../apps/portal_web/e2e/journey.e2e.ts#L38) | 10.6s |
| 43 | 逐一点击运营与内控菜单，核对激活项、页面标题与桌面和手机宽度 | [layout.e2e.ts 第 32 行](../../apps/portal_web/e2e/layout.e2e.ts#L32) | 13.2s |
| 44 | 逐一点击客户管理员菜单，核对窄屏布局和令牌快捷方式 | [layout.e2e.ts 第 48 行](../../apps/portal_web/e2e/layout.e2e.ts#L48) | 3.7s |
| 45 | Lens 追踪导入、时间线、调查证据、发布回滚与评测门禁 | [lens.e2e.ts 第 8 行](../../apps/portal_web/e2e/lens.e2e.ts#L8) | 14.3s |
| 46 | 连接轮换、试跑超时保护、各阶段下发回读与回退 | [model-releases.e2e.ts 第 4 行](../../apps/portal_web/e2e/model-releases.e2e.ts#L4) | 4.2s |
| 47 | 离线样本的配额、故障、拒绝、退役与记录取回 | [offline-lab.e2e.ts 第 4 行](../../apps/portal_web/e2e/offline-lab.e2e.ts#L4) | 3.3s |
| 48 | 公开模型广场筛选、复制、费用试算、登录入口和第三方许可 | [platform.e2e.ts 第 4 行](../../apps/portal_web/e2e/platform.e2e.ts#L4) | 2.9s |
| 49 | 运行中心按角色查看告警、服务、运行历史和安全重试 | [platform.e2e.ts 第 51 行](../../apps/portal_web/e2e/platform.e2e.ts#L51) | 3.3s |
| 50 | 实验渠道仅导入本机报告，实际型号不同不得显示通过，四个预设不带凭证 | [platform.e2e.ts 第 86 行](../../apps/portal_web/e2e/platform.e2e.ts#L86) | 2.2s |
| 51 | 手机导航可收合、切换功能和直达入口，页面不横向溢出 | [platform.e2e.ts 第 136 行](../../apps/portal_web/e2e/platform.e2e.ts#L136) | 2.1s |
| 52 | 只读核对账本恢复报告 | [platform.e2e.ts 第 158 行](../../apps/portal_web/e2e/platform.e2e.ts#L158) | 906ms |
| 53 | 接入向导、临时凭据、文档示例与流式首调清单 | [playground.e2e.ts 第 21 行](../../apps/portal_web/e2e/playground.e2e.ts#L21) | 2.3s |
| 54 | 同题对比、单侧限流、截断响应与错误脱敏 | [playground.e2e.ts 第 88 行](../../apps/portal_web/e2e/playground.e2e.ts#L88) | 6.7s |
| 55 | 直达 Playground 后可停止生成，不标记为首调成功 | [playground.e2e.ts 第 130 行](../../apps/portal_web/e2e/playground.e2e.ts#L130) | 1.8s |
| 56 | 按组织启用预扣，令牌调用用完次数后拦截并核对点账 | [point-gateway.e2e.ts 第 4 行](../../apps/portal_web/e2e/point-gateway.e2e.ts#L4) | 5.8s |
| 57 | 组织灰度汇率由第二人复核并按全量基线回退 | [point-gateway.e2e.ts 第 51 行](../../apps/portal_web/e2e/point-gateway.e2e.ts#L51) | 8.3s |
| 58 | 点点试运行按套餐、加量、赠送扣减，按付费批次退款并由客户核对 | [point-wallet.e2e.ts 第 4 行](../../apps/portal_web/e2e/point-wallet.e2e.ts#L4) | 4.8s |
| 59 | 运营在审批草稿配置失败口径和条件倍率，不发布 | [point-wallet.e2e.ts 第 65 行](../../apps/portal_web/e2e/point-wallet.e2e.ts#L65) | 1.8s |
| 60 | 客户管理员设置试运行补点，保存检查、限额与停用 | [point-wallet.e2e.ts 第 80 行](../../apps/portal_web/e2e/point-wallet.e2e.ts#L80) | 3.6s |
| 61 | 模型验真按渠道建档，演练五库异常和复测，导出脱敏证据 | [probes.e2e.ts 第 18 行](../../apps/portal_web/e2e/probes.e2e.ts#L18) | 6.5s |
| 62 | 导入独立基准与授权采样，按任务提交，限额后复核并复测 | [probes.e2e.ts 第 48 行](../../apps/portal_web/e2e/probes.e2e.ts#L48) | 5.6s |
| 63 | 演练链接直达异常档案，切换渠道时隔离记录 | [probes.e2e.ts 第 73 行](../../apps/portal_web/e2e/probes.e2e.ts#L73) | 2.5s |
| 64 | 网关协议预检、工具和结构化输出、流量状态回读 | [protocol.e2e.ts 第 4 行](../../apps/portal_web/e2e/protocol.e2e.ts#L4) | 1.5s |
| 65 | 管理 API 探测和协议下载 | [protocol.e2e.ts 第 35 行](../../apps/portal_web/e2e/protocol.e2e.ts#L35) | 1.5s |
| 66 | 网关配置仿真、双人审批、路由分组、降级、缓存和预算发布，移动端恢复，审计员只读 | [routing.e2e.ts 第 4 行](../../apps/portal_web/e2e/routing.e2e.ts#L4) | 30.4s |
| 67 | 沙箱回调丢失后主动补单、重复回调、双人审批原路退款与三方对账 | [sandbox-payments.e2e.ts 第 4 行](../../apps/portal_web/e2e/sandbox-payments.e2e.ts#L4) | 7.3s |
| 68 | 内控建立部门树、调上级、管理员任免、项目与令牌、员工调岗停启 | [staff-control.e2e.ts 第 19 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L19) | 17.8s |
| 69 | 内控审批中心分离申请与审批，调整和取消预算，关停与恢复内容留存 | [staff-control.e2e.ts 第 122 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L122) | 15.2s |
| 70 | 成本分摊，月份、部门和七种分组，下载真实 CSV | [staff-control.e2e.ts 第 167 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L167) | 7.1s |
| 71 | 内容调阅由第二名合规人员审批，申请人读取加密测试内容 | [staff-control.e2e.ts 第 204 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L204) | 5.6s |
| 72 | 目录增量预览、建档、调岗及离职 | [staff-control.e2e.ts 第 231 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L231) | 5.7s |
| 73 | 审批流程按业务配置并回读、还原 | [staff-control.e2e.ts 第 262 行](../../apps/portal_web/e2e/staff-control.e2e.ts#L262) | 3.6s |
| 74 | 财务核对回单与实收，复核入账、拒绝重复转账和退款、登记对公退款 | [staff-money.e2e.ts 第 4 行](../../apps/portal_web/e2e/staff-money.e2e.ts#L4) | 11.5s |
| 75 | 财务调整单日充值和退款上限，校验后恢复原值 | [staff-money.e2e.ts 第 61 行](../../apps/portal_web/e2e/staff-money.e2e.ts#L61) | 2.4s |
| 76 | 月结账单导出、全局宽限、单笔宽限、审批核销和查询已结清 | [staff-money.e2e.ts 第 84 行](../../apps/portal_web/e2e/staff-money.e2e.ts#L84) | 6.9s |
| 77 | 运营申请兑换码，财务复核，一次性 CSV 导出和取消 | [staff-money.e2e.ts 第 129 行](../../apps/portal_web/e2e/staff-money.e2e.ts#L129) | 4.1s |
| 78 | 合规签核更新、撤销自动关停、补签和主动开关开户 | [staff-organizations.e2e.ts 第 4 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L4) | 3.9s |
| 79 | 实名查看与人工审核、运营开户、改价格等级、授信、冻结和审批解冻 | [staff-organizations.e2e.ts 第 50 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L50) | 10.3s |
| 80 | 客户详情各标签、成员停用、令牌限额、调账和余额核对 | [staff-organizations.e2e.ts 第 122 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L122) | 5.5s |
| 81 | 内容安全阈值、违规筛选、敏感词增删、短信黑名单和邮件记录 | [staff-organizations.e2e.ts 第 168 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L168) | 6.2s |
| 82 | 增强审核试样、发布与历史回退 | [staff-organizations.e2e.ts 第 222 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L222) | 2.2s |
| 83 | 运营按行为配置窗口和二次认证并恢复 | [staff-organizations.e2e.ts 第 249 行](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L249) | 3.5s |
| 84 | 运营发布价目，财务审批后试算、上架模型、编辑与隐藏 | [staff-products.e2e.ts 第 4 行](../../apps/portal_web/e2e/staff-products.e2e.ts#L4) | 8.7s |
| 85 | 套餐经撤回、驳回、发布后下架，显示已下架开关有效 | [staff-products.e2e.ts 第 100 行](../../apps/portal_web/e2e/staff-products.e2e.ts#L100) | 14.0s |
| 86 | 渠道创建、筛选、编辑、写入凭证、健康、停启与归档 | [staff-products.e2e.ts 第 146 行](../../apps/portal_web/e2e/staff-products.e2e.ts#L146) | 7.5s |
| 87 | 自定义角色创建、编辑、授权与回收、账号停启、只读审计员和角色删除 | [staff-system.e2e.ts 第 4 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L4) | 10.1s |
| 88 | accounts 按账号搜索，首尾页、上下页和页码切换 | [staff-system.e2e.ts 第 106 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L106) | 2.3s |
| 89 | employees 按账号搜索，首尾页、上下页和页码切换 | [staff-system.e2e.ts 第 106 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L106) | 2.2s |
| 90 | 审计日志按全字段检索、翻页、查详情和校验完整性 | [staff-system.e2e.ts 第 127 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L127) | 2.2s |
| 91 | 财务账号不能直达账号管理或员工管理，权限提示不触发受限查询，退出后需重新登录 | [staff-system.e2e.ts 第 161 行](../../apps/portal_web/e2e/staff-system.e2e.ts#L161) | 1.5s |
| 92 | 供应商本地快照触发余量工单、调降权重与独立准入门禁 | [supply-control.e2e.ts 第 4 行](../../apps/portal_web/e2e/supply-control.e2e.ts#L4) | 6.0s |
| 93 | 独立审题改变本月题集，重新建档并执行事件抽检 | [supply-control.e2e.ts 第 58 行](../../apps/portal_web/e2e/supply-control.e2e.ts#L58) | 7.3s |
| 94 | 失败调用核查、合同单价测算、独立审批并向客户展示赠额流水 | [supply-control.e2e.ts 第 95 行](../../apps/portal_web/e2e/supply-control.e2e.ts#L95) | 7.1s |
| 95 | 向量版本试跑后由另一人放行，核对上游报价后送审并撤回 | [supply-control.e2e.ts 第 134 行](../../apps/portal_web/e2e/supply-control.e2e.ts#L134) | 5.1s |
| 96 | 统一入口按角色展示菜单，旧书签重新验权 | [workspace.e2e.ts 第 4 行](../../apps/portal_web/e2e/workspace.e2e.ts#L4) | 1.4s |
| 97 | 集成管理仅管理员可改规则，刷新持久化，审计员只读 | [workspace.e2e.ts 第 22 行](../../apps/portal_web/e2e/workspace.e2e.ts#L22) | 3.2s |
| 98 | 概览刷新并按指标下钻，键盘搜索只跳到授权页面 | [workspace.e2e.ts 第 50 行](../../apps/portal_web/e2e/workspace.e2e.ts#L50) | 2.4s |
| 99 | 网关目录和受控发布，护栏试检，工具、代理和透传 | [zz-gateway.e2e.ts 第 4 行](../../apps/portal_web/e2e/zz-gateway.e2e.ts#L4) | 7.7s |
| 100 | 项目密钥和组织洞察，按证据发布信号护栏 | [zz-gateway.e2e.ts 第 71 行](../../apps/portal_web/e2e/zz-gateway.e2e.ts#L71) | 6.3s |
| 101 | 客户目录翻页、名称检索、实名后开户和团队日志策略 | [zzz-customer-directory.e2e.ts 第 4 行](../../apps/portal_web/e2e/zzz-customer-directory.e2e.ts#L4) | 5.4s |
| 102 | 上架资料、成员、真实准入检查、撤回、驳回、双人发布与下架 | [zzzz-product.e2e.ts 第 4 行](../../apps/portal_web/e2e/zzzz-product.e2e.ts#L4) | 7.0s |
| 103 | 白牌品牌色、链接、员工后台、内控关闭和留存状态 | [brand.white.ts 第 4 行](../../apps/portal_web/e2e/brand.white.ts#L4) | 2.5s |
| 104 | 隔离身份源：管理员预登记、远程下线、应急双人申请、复核和收回 | [session.recovery.ts 第 4 行](../../apps/portal_web/e2e/session.recovery.ts#L4) | 15.5s |

## 本机 8890 演示

在不带测试埋点的构建中，分别用以下身份展开页面帮助，再对清单中的每个链接核对聚焦条目和正文。36 个有清单条目的页面共展示 164 项，164 个带功能编号的直达链接全部通过。

| 演示身份 | 页面 | 展示数量 |
| --- | --- | ---: |
| `admin` | [/admin/gateway](http://localhost:8890/admin/gateway) | 12 / 12 |
| `admin` | [/admin/routing](http://localhost:8890/admin/routing) | 21 / 21 |
| `admin` | [/admin/channels](http://localhost:8890/admin/channels) | 17 / 17 |
| `demo` | [/admin/my/overview](http://localhost:8890/admin/my/overview) | 5 / 5 |
| `admin` | [/admin/catalog](http://localhost:8890/admin/catalog) | 5 / 5 |
| `admin` | [/admin/customer-management](http://localhost:8890/admin/customer-management) | 9 / 9 |
| `admin` | [/admin/system/accounts](http://localhost:8890/admin/system/accounts) | 3 / 3 |
| `admin` | [/admin/system/roles](http://localhost:8890/admin/system/roles) | 2 / 2 |
| `admin` | [/admin/key-policies](http://localhost:8890/admin/key-policies) | 2 / 2 |
| `demo` | [/admin/my/members](http://localhost:8890/admin/my/members) | 1 / 1 |
| `admin` | [/admin/departments](http://localhost:8890/admin/departments) | 2 / 2 |
| `admin` | [/admin/employees](http://localhost:8890/admin/employees) | 1 / 1 |
| `demo` | [/admin/my/tokens](http://localhost:8890/admin/my/tokens) | 6 / 6 |
| `demo` | [/admin/my/notifications](http://localhost:8890/admin/my/notifications) | 3 / 3 |
| `demo` | [/admin/my/usage](http://localhost:8890/admin/my/usage) | 1 / 1 |
| `admin` | [/admin/price-books](http://localhost:8890/admin/price-books) | 7 / 7 |
| `admin` | [/admin/statements](http://localhost:8890/admin/statements) | 3 / 3 |
| `demo` | [/admin/my/billing](http://localhost:8890/admin/my/billing) | 4 / 4 |
| `admin` | [/admin/governance](http://localhost:8890/admin/governance) | 5 / 5 |
| `admin` | [/admin/overview](http://localhost:8890/admin/overview) | 3 / 3 |
| `admin` | [/admin/customer-orgs](http://localhost:8890/admin/customer-orgs) | 2 / 2 |
| `admin` | [/admin/payments](http://localhost:8890/admin/payments) | 7 / 7 |
| `admin` | [/admin/refunds](http://localhost:8890/admin/refunds) | 1 / 1 |
| `admin` | [/admin/redeem](http://localhost:8890/admin/redeem) | 1 / 1 |
| `admin` | [/admin/plans](http://localhost:8890/admin/plans) | 3 / 3 |
| `compliance` | [/admin/content-access](http://localhost:8890/admin/content-access) | 1 / 1 |
| `admin` | [/admin/moderation](http://localhost:8890/admin/moderation) | 5 / 5 |
| `admin` | [/admin/compliance](http://localhost:8890/admin/compliance) | 1 / 1 |
| `admin` | [/admin/insights](http://localhost:8890/admin/insights) | 4 / 4 |
| `admin` | [/admin/system/audit](http://localhost:8890/admin/system/audit) | 1 / 1 |
| `admin` | [/admin/lens](http://localhost:8890/admin/lens) | 2 / 2 |
| `admin` | [/admin/intelligence](http://localhost:8890/admin/intelligence) | 2 / 2 |
| `admin` | [/admin/lens-insights](http://localhost:8890/admin/lens-insights) | 1 / 1 |
| `admin` | [/admin/runtime](http://localhost:8890/admin/runtime) | 18 / 18 |
| `admin` | [/admin/approvals](http://localhost:8890/admin/approvals) | 1 / 1 |
| `lead1` | [/admin/cost-report](http://localhost:8890/admin/cost-report) | 2 / 2 |
