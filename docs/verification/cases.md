# 最终构建的浏览器用例

从两次独立启动的 Playwright 实测日志中提取。每行对应一项通过的场景。耗时包含页面等待和断言。未收录请求内容、响应头或临时账号。

| 运行 | 场景 | 用时 |
| --- | --- | ---: |
| 常规 | [概览复制账号、联系手机验证码失败重试与更换、组织模型搜索筛选和复制](../../apps/portal_web/e2e/customer-console.e2e.ts#L33) | 2.0s |
| 常规 | [注册及企业实名校验、沙箱驳回后重提、证件脱敏与未开户限制](../../apps/portal_web/e2e/customer-console.e2e.ts#L95) | 2.0s |
| 常规 | [未读通知与余额提醒开关、自定义非法金额和默认值恢复](../../apps/portal_web/e2e/customer-console.e2e.ts#L130) | 1.6s |
| 常规 | [调用列表空态、缓存及思考 token、套餐、截断、失败与第 51 条翻页](../../apps/portal_web/e2e/customer-console.e2e.ts#L156) | 1.2s |
| 常规 | [令牌签发、白名单格式与清空、三类限额保存与取消、调用和吊销](../../apps/portal_web/e2e/customer-console.e2e.ts#L202) | 5.4s |
| 常规 | [添加成员、重复拒绝、角色隔离、停用成员并吊销关联令牌](../../apps/portal_web/e2e/customer-console.e2e.ts#L272) | 3.6s |
| 常规 | [沙箱充值、回单格式与上传、超余额退款拒绝、原路与对公退款冻结](../../apps/portal_web/e2e/customer-console.e2e.ts#L323) | 2.6s |
| 常规 | [套餐余额不足、兑换码一次生效、响应丢失后刷新重试和主动再买](../../apps/portal_web/e2e/customer-console.e2e.ts#L380) | 3.1s |
| 常规 | [后付费组织核对授信、账单金额和 Excel 导出](../../apps/portal_web/e2e/customer-console.e2e.ts#L435) | 1.7s |
| 常规 | [客户从注册到调用计费的完整旅程](../../apps/portal_web/e2e/journey.e2e.ts#L38) | 7.1s |
| 常规 | [逐一点击运营与内控菜单，核对激活项、页面标题与桌面和手机宽度](../../apps/portal_web/e2e/layout.e2e.ts#L27) | 4.8s |
| 常规 | [逐一点击客户管理员菜单，核对窄屏布局和令牌快捷方式](../../apps/portal_web/e2e/layout.e2e.ts#L41) | 2.0s |
| 常规 | [公开模型广场筛选、复制、费用试算、登录入口和第三方许可](../../apps/portal_web/e2e/platform.e2e.ts#L4) | 2.5s |
| 常规 | [运行中心按角色查看告警、服务、运行历史和安全重试](../../apps/portal_web/e2e/platform.e2e.ts#L51) | 2.7s |
| 常规 | [实验渠道仅导入本机报告，实际型号不同不得显示通过，四个预设不带凭证](../../apps/portal_web/e2e/platform.e2e.ts#L86) | 1.7s |
| 常规 | [手机导航可收合、切换后台和直达入口，页面不横向溢出](../../apps/portal_web/e2e/platform.e2e.ts#L128) | 1.5s |
| 常规 | [内控建立部门树、调上级、管理员任免、项目与令牌、员工调岗停启](../../apps/portal_web/e2e/staff-control.e2e.ts#L19) | 15.0s |
| 常规 | [内控审批中心分离申请与审批，调整和取消预算，关停与恢复内容留存](../../apps/portal_web/e2e/staff-control.e2e.ts#L122) | 9.5s |
| 常规 | [成本分摊，月份、部门和七种分组，下载真实 CSV](../../apps/portal_web/e2e/staff-control.e2e.ts#L160) | 4.0s |
| 常规 | [内容调阅由第二名合规人员审批，申请人读取加密测试内容](../../apps/portal_web/e2e/staff-control.e2e.ts#L182) | 4.2s |
| 常规 | [财务核对回单与实收，复核入账、拒绝重复转账和退款、登记对公退款](../../apps/portal_web/e2e/staff-money.e2e.ts#L4) | 8.5s |
| 常规 | [财务调整单日充值和退款上限，校验后恢复原值](../../apps/portal_web/e2e/staff-money.e2e.ts#L61) | 1.9s |
| 常规 | [月结账单导出、全局宽限、单笔宽限、审批核销和查询已结清](../../apps/portal_web/e2e/staff-money.e2e.ts#L84) | 5.7s |
| 常规 | [运营申请兑换码，财务复核，一次性 CSV 导出和取消](../../apps/portal_web/e2e/staff-money.e2e.ts#L129) | 4.2s |
| 常规 | [合规签核更新、撤销自动关停、补签和主动开关开户](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L4) | 3.9s |
| 常规 | [实名查看与人工审核、运营开户、改价格等级、授信、冻结和审批解冻](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L48) | 10.2s |
| 常规 | [客户详情各标签、成员停用、令牌限额、调账和余额核对](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L120) | 5.1s |
| 常规 | [内容安全阈值、违规筛选、敏感词增删、短信黑名单和邮件记录](../../apps/portal_web/e2e/staff-organizations.e2e.ts#L166) | 7.2s |
| 常规 | [运营发布价目，财务审批后试算、上架模型、编辑与隐藏](../../apps/portal_web/e2e/staff-products.e2e.ts#L4) | 5.6s |
| 常规 | [套餐经撤回、驳回、发布后下架，显示已下架开关有效](../../apps/portal_web/e2e/staff-products.e2e.ts#L88) | 10.4s |
| 常规 | [渠道创建、筛选、编辑、写入凭证、健康、停启与归档](../../apps/portal_web/e2e/staff-products.e2e.ts#L132) | 6.2s |
| 常规 | [自定义角色创建、编辑、授权与回收、账号停启、只读审计员和角色删除](../../apps/portal_web/e2e/staff-system.e2e.ts#L4) | 8.2s |
| 常规 | [accounts 按账号搜索，首尾页、上下页和页码切换](../../apps/portal_web/e2e/staff-system.e2e.ts#L106) | 1.3s |
| 常规 | [employees 按账号搜索，首尾页、上下页和页码切换](../../apps/portal_web/e2e/staff-system.e2e.ts#L106) | 1.3s |
| 常规 | [审计日志按全字段检索、翻页、查详情和校验完整性](../../apps/portal_web/e2e/staff-system.e2e.ts#L127) | 1.7s |
| 常规 | [财务账号不能直达账号管理或员工管理，权限提示不触发受限查询，退出后需重新登录](../../apps/portal_web/e2e/staff-system.e2e.ts#L161) | 1.2s |
| 白牌 | [白牌品牌色、链接、员工后台、内控关闭和留存状态](../../apps/portal_web/e2e/brand.white.ts#L4) | 1.4s |
