# ADR 0025　统一工作台与管理脚手架选择

2026-12-19，当前在本地改造分支试行。界面入口取代 ADR 0022 的多入口描述，沿用其操作授权、身份信任和分权约束。

## 采用的方案

沿用 Vue 3、FastAPI、Keycloak 和 Casbin，在原有工作台移植 foundation-platform 的菜单组织、功能点与权限筛选思路。支付、结算、审批、审计、模型路由继续使用现有事务与事件契约。若组织要求在两种直接复用方式中选一个，优先选 **foundation 前端配 Python**。当前仓库已有成熟 Vue 页面，直接换 React 的收益不足以覆盖重写与回归成本。

## 比较依据

核对 [foundation-platform 的固定版本 dc8d3bc](https://github.com/vinnyren/foundation-platform/tree/dc8d3bc2a3642e3fa19a17e14169b381468cfc91) 与网关基线 `1bbfa2e`。Foundation 的 [登录服务](https://github.com/vinnyren/foundation-platform/blob/dc8d3bc2a3642e3fa19a17e14169b381468cfc91/backend/foundation-admin/src/main/java/com/hxgs/admin/module/system/login/service/LoginService.java#L237-L262) 汇总角色与菜单并按环境筛选，[前端菜单检索](https://github.com/vinnyren/foundation-platform/blob/dc8d3bc2a3642e3fa19a17e14169b381468cfc91/frontend/src/layout/components/menu-entries.ts) 限制为可见、已注册叶子。其 [React 与 Ant Design 前端](https://github.com/vinnyren/foundation-platform/blob/dc8d3bc2a3642e3fa19a17e14169b381468cfc91/frontend/package.json) 和 [Spring Boot 后端](https://github.com/vinnyren/foundation-platform/blob/dc8d3bc2a3642e3fa19a17e14169b381468cfc91/backend/pom.xml) 与现有栈不同。网关[既有授权决策](0022-console-rbac-with-code-defined-permissions-and-custom-roles.md)已借鉴该设计。

| 评估项 | 整套 Foundation | Foundation 前端 + Python | 本期沿用 Vue + Python |
| --- | --- | --- | --- |
| 能直接获得什么 | 通用后台、组织、岗位与权限管理 | React 布局、导航、表单和通用模块 | 现有计费、模型、治理和白牌页面与测试 |
| 权限权威 | 需明确 Java 与网关谁维护员工、客户、资源范围以及撤权事件 | Python 保持权威，适配菜单、权限串、登录回调和错误格式 | Python 在每次 API 请求校验，按当前身份返回可见菜单 |
| 一致性与迁移 | 需处理跨服务审批、账务事务、异常补偿与历史审计迁移 | 账本不迁移，重写 Vue 业务页面和状态、重做交互验收 | 只迁移导航和新增能力的数据，兼容旧链接 |
| 适用条件 | 已有集团 Java 身份中心且可验证统一审计及撤权时效 | 组织必须统一 React 设计系统并有迁移资源 | 现有 Vue、Python 团队，需持续交付 |
| 决定 | 本期不引入 | 保留为有条件备选 | 采用 |

这是基于代码、依赖、迁移范围和测试复用的工程判断。没有做三种实现的性能对跑。三份独立设计在授权来源、迁移、可测试性、范围隔离和技术栈五项均收敛到同一方向。选择按资源授权的设计，吸收观测的计量范围说明和治理的版本复核。只做本地复核，未将源码与材料交给外部模型评审。

## 登录与权限流程

1. 模型广场保留公开浏览。所有账号从 `/admin` 登录，按已配置的身份源认证。客户注册激活后刷新成员和菜单。白牌读取品牌与站点能力。
2. 员工平台角色、自定义角色和部门授权决定员工权限。客户只按认证域及当前有效组织关系取得自助菜单。两类身份即使 subject 相同也不合并。跨身份源单点切换需要企业目录的显式绑定，当前保持独立身份验证。
3. [服务端目录](../../apps/portal_api/src/portal_api/console_menu.py)通过 `/api/v1/console/menus` 下发一棵工作台树。[前端](../../apps/portal_web/src/WorkspaceLayout.vue)仅渲染授权叶子，搜索只匹配这些叶子。旧 `/ops/*`、`/control/*` 与 `/console/*` 仅作重定向。审批导航保留一处。所有业务 API 继续独立校验。
4. `/me.permissions` 表示可展示动作的并集，`global_permissions` 表示全局授权。部门报表先获取授权部门。全局观测、集成和跨部门治理只允许全部范围的自定义角色。内控关闭时过滤菜单、授予目录、部门审批及内控 API。
5. 客户令牌、授权、调阅与支付仍按原域校验。治理凭证需要异人复核，运维操作只开放既有白名单。渠道健康阈值仅用于计量告警提示，修改须有平台管理权限、变更原因、前值比对与审计。

## 升级和回退

- 先保留数据库、现有渠道和品牌配置快照。执行 PostgreSQL 0028，核对所有原有模型的类型。只有明确标注向量且没有对话能力的旧记录才推断为向量，其他默认大模型对话。逐条校验协议、维度、上游兼容性与别名，再同步网关。
- 暂停归档搬迁，ClickHouse 主表与暂存表执行 0011、0012，日汇总执行 0013。检查每个副本字段对齐。仅重算有完整明细的期间，必要时先恢复已归档数据。不可把空值强制填成成功、零延迟或零成本。
- 发布合约与消费端后再开新路由。员工和客户旧前端与新菜单不兼容，静态资源与 API 应一起切流。回退时先停止新增协议流量、排空未结预扣，再一起回退前端与服务。保留已写的兼容列和证据，避免无条件降级删除新配置。
