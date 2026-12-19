# 白牌实例用一个开关关掉内控模块，但保留 staff realm 给品牌运营人员登录

白牌实例（ADR-0003）只做对外运营，不服务某家企业的内部部门。方案 5.14 原写「白牌实例关闭内控模块（部门、员工、项目、预算、成本分摊、`staff` realm）」。落地时发现运营后台本身（价目表、开户、授信审批、内容安全处置、渠道管理）的操作人也要有身份、角色与 maker-checker，而这些角色（`operations`、`finance`、`compliance`、`platform_admin`、`auditor`）都定义在 `staff` realm。去掉 `staff` realm 就得为运营人员另造一套登录与角色。

所以白牌实例**保留 `staff` realm**，但只给品牌方的运营人员用；关掉的是「内控」这一业务面：

- 一个部署级开关 `internalControl.enabled`（门户 `PORTAL_INTERNAL_CONTROL_ENABLED`），白牌实例设为 `false`。
- 关闭时门户的内控接口一律 404：部门、员工、项目、角色绑定、部门令牌、部门预算申请、内容留存开关与调阅、成本分摊报表。审批、审计、令牌吊销等两边共用的接口不受影响。
- 公开的 `/api/v1/web-config` 带出开关，前端不显示内控后台，直接访问 `/control` 也被路由守卫挡回。
- chart 不部署只服务内控的定时任务：`budget-guard`、`sync-staff`。客户留存清理任务 `shred-content` 独立运行。

## Considered Options

- **按方案原文去掉 `staff` realm**：运营人员挂到 `customer` realm 或另建 realm。前者混淆了「付费方成员」和「平台员工」（`customer` realm 的角色门户一律不信，ADR-0011）；后者等于复制一份 `staff` realm。不取。
- **白牌实例用裁掉内控代码的镜像**：违反「同一镜像、禁止代码分支」（方案 5.14）。不取。
- **只在前端隐藏**：接口仍在，白牌运营人员若被误授 `dept_admin` 之类角色仍能建部门、发部门令牌。接口层 404 才是真关。

## Consequences

- 开关是部署级的，不随数据迁移：同一实例从自营改为白牌时，已有的部门、部门令牌不会被清理，只是不可再管理；应在改开关前吊销部门令牌。
- 白牌实例的 `staff` realm 仍按 P1 要求强制 2FA，品牌方运营人员同样受约束。
- 以后新增内控接口须挂 `dependencies=INTERNAL_CONTROL`，新增内控定时任务须加进 chart 的内控任务列表；CI 用白牌 values 断言这些任务不被渲染。
