# 枢衡 AI 网关界面规范

更新于 2026-12-20。页面职责与路径见[页面地图](docs/verification/page-map.md)。

## 用户确认的方向

- 沿用 Vue 3，使用浅色企业工作台。运营和内控以表格、状态和异常处置为主，客户先看接入、可用额度、用量和费用。
- 一个工作台按角色下发业务菜单，员工与组织成员保留各自的数据范围。白牌使用站点品牌配置。桌面与窄屏都用真实浏览器验收。
- 常规业务按角色操作。后台任务展示状态、历史和告警，重试受控。数据销毁与基础设施只读。上游密钥只写不回显。

## 品牌资产

- 用户确认保留运行时品牌配置。
- 发行包的 [brand.json](apps/portal_web/public/brand/brand.json) 使用「枢衡 AI 网关」，读取失败时回退为「AI 网关」。站名、标志、主题色、页脚、客服与备案入口沿用 [brand.ts](apps/portal_web/src/brand.ts) 和 [site.ts](apps/portal_web/src/site.ts)。白牌无图标时显示其站名。不能在图形、打印页或组件内固定主品牌。系统图标取本地 Lucide 集合。

## 工作台与交互

工作概览按权限加载指标，通过日期下钻到用量分析。客户目录在 620 px 及以下改为按组织分行的列表，保留状态、映射与详情入口。见[桌面与窄屏对照](docs/verification/shuheng-v19.md)。

- 共用 [workspace.css](apps/portal_web/src/workspace.css) 的根变量。桌面顶栏高 64 px，侧栏宽 224 px，页面边距 18 至 40 px。白色内容面、低对比边框、深蓝灰文字。品牌色表达选中项和主操作。成功、警告、失败同时带文字。
- 使用系统无衬线字，中文优先苹方或微软雅黑，金额和用量使用等宽数字，标识符用等宽字。区分模型展示名、可复制模型 ID、网关别名和上游回报版本。
- 顶部保留模型广场和管理工作台。侧栏标示当前功能，员工可搜索获授权的菜单。宽度不超过 760 px 时使用 [WorkspaceNav](apps/portal_web/src/WorkspaceNav.vue) 的收合目录，切页收起。表格和代码块在容器内滚动。重要告警及可处理动作在手机首屏直接可见。
- 优先沿用 VeanUI 和 [ActionDialog](apps/portal_web/src/staff/ActionDialog.vue)。危险操作明确对象、后果和原因。余额变动的重复提交沿用同一次业务操作号。提交中锁定操作，失败后保留可改的输入。
- 空数据提示去向，失败显示错误，未上报单独标识。权限不足时不发起受限查询。保持键盘焦点可见，尊重减少动态效果设置。

## 样板与检查

以下样板由 Agent 选定。共用样式已覆盖三端壳层，新增业务页面按所在端复用下列组件。

| 类型 | 样板 | 检查内容 |
| --- | --- | --- |
| 公开与白牌 | [模型广场](apps/portal_web/src/views/MarketplacePage.vue) | 筛选、单价与单位、试算、复制 ID、品牌色和站名 |
| 客户 | [概览](apps/portal_web/src/views/customer/OverviewPage.vue) | 令牌入口、余额分类、用量样本范围、无数据接入指引 |
| 运营 | [运行中心](apps/portal_web/src/views/ops/RuntimePage.vue) | 异常优先、筛选和历史，销毁任务没有执行按钮 |
| 内控 | [成本报表](apps/portal_web/src/views/control/CostReportPage.vue) | 月份、部门、分组、金额和导出一致 |
| 打印 | [账单摘要](apps/portal_web/src/StatementPrint.vue) | 隐藏导航与操作区，只保留本张账单及品牌 |

按 1440 × 900 与 390 × 844 检查导航、溢出、弹窗、按键与下载。参见[浏览器验收](docs/verification/delivery.md)。
