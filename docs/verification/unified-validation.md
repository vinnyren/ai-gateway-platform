# 统一工作台验证记录

2026-12-19，本地分支 `codex/unified-management`，业务代码截至 `e6d9009`。测试使用合成数据。尚未开放正式分摊、全链路自动切流和验真认证。[当前复审与修改建议](unified-review.md) · [架构选择和升级次序](../adr/0025-unified-workspace.md) · [浏览器 API 矩阵](unified-api-matrix.md)

## 结果与覆盖边界

| 检查 | 结果 | 验证内容及限制 |
| --- | --- | --- |
| Python 白盒与服务集成 | 收集 664 项，分批均通过 | PostgreSQL、ClickHouse、Valkey、S3 兼容服务、LiteLLM 管理接口、迁移和故障场景。22 条依赖警告仍在 |
| 前端单元测试 | 12 个文件，26 项通过 | 包含菜单、表单和业务显示逻辑 |
| Chromium 黑盒 | 常规 42 项、白牌 1 项通过 | 涵盖授权导航、旧链接、审批、令牌、渠道、计量、下载、留存复核、分摊异议、白牌关闭内控等 |
| 浏览器跟踪 | 43 份，921 次完成的点击，159/159 个门户 API 操作观察到 2xx | 包含重复点击和自动加载。没有证明每个控件在每组权限、参数及错误分支下均已操作。原始跟踪可能含临时身份和响应内容，仅保存聚合矩阵 |
| 模型接入工具 | 22 项离线用例通过，已含在 Python 总数中 | 验证构造、流式、用量、返回型号及受限转发。向量和重排另以真实 LiteLLM 路由配模拟上游验证。未重新请求千帆或火山，历史样本见[模型报告](models.md) |
| 代码与契约 | Ruff 检查和格式、mypy 273 个源文件、4 条依赖契约、OpenAPI 对齐、Vue 类型检查和生产构建通过 | Vite 提示部分压缩后分块超过 500 kB，建议按页面拆分依赖并跟踪首屏资源 |
| 部署模板 | Helm 3.18.6 的 lint、渲染与预检查配置断言通过 | 默认、内置 Valkey、外置服务、Sentinel、白牌、压测六种组合。没有部署集群或压测真实流量 |

### 重跑记录

- 首轮发现模型试跑使用的临时渠道缺少协议字段，补充对话类型后重跑模型工具。浏览器首轮发现搜索框标签匹配存在歧义，调整精确选择器后整套重跑。
- 早期拒写测试会临时修改 Valkey 全局副本限制。并行测试出现写入被拒，已确认原配置恢复。已将拒写用例与 CI 改到独立故障实例，避免影响其他逻辑数据库。见[故障测试](../../packages/gateway_ext/tests/test_publisher.py)。
- 完整 Python 运行 663 项通过，`test_company_report_by_department` 在 ClickHouse 初始化数据库时发生一次 `httpx.ReadTimeout`，尚未进入业务断言。先前已通过的 21 项位于 `packages/contracts/tests` 下的 `test_clickhouse_migrate.py`、`test_valkey.py`、`test_litellm_admin_contract.py`。关闭专用高可用和代理测试环境后，排除这三个文件，其他 643 项全部重跑通过，含该超时用例。未调整断言或放宽超时。以上为分批结果。
- 额外构造成本缺报、两家供应商差额相抵和低样本全败三组数据。仍可触发的业务问题见[当前复审](unified-review.md)，不计入通过数。

### 复核入口

按 [README 的本地前提](../../README.md) 配置独立测试数据库及服务。使用 `python -m pytest -q -rs` 并核对跳过项。浏览器测试使用 [Playwright 测试台](../../apps/portal_web/playwright.config.ts)，在 `apps/portal_web` 运行 `pnpm test`、`pnpm typecheck`、`pnpm build` 和 `E2E_PORT=8894 pnpm exec playwright test --trace on --output=test-results/standard`。白牌模式使用 `E2E_PORT=8895 E2E_WHITE_LABEL=1 pnpm exec playwright test --trace on --output=test-results/white`。先确认两个端口空闲，防止复用已运行的演示服务。回到仓库根目录用 `python tools/e2e/coverage_report.py 常规跟踪目录 白牌跟踪目录` 生成脱敏矩阵。后续测试请使用独立服务，尤其不要用演示或业务数据跑故障注入。

## 演示与界面

当前机器的[统一入口](http://localhost:8890/admin)和[体验指南](http://localhost:8890/demo)仅用于本机演示。选择“员工登录”或客户“登录 / 注册”后点选身份，无需密码。切换时先退出。使用模拟身份、外部业务服务和合成数据，不能用于公网。白牌通过同一工作台的品牌与功能开关验证。

| 身份 | 演示账号 | 实测可见菜单数 | 检查重点 |
| --- | --- | ---: | --- |
| 平台管理 | `admin` | 24 | 渠道、模型用量、集成管理 |
| 运营 | `ops` | 16 | 业务入口与审批 |
| 财务 | `finance` | 15 | 成本复核和差异 |
| 审计 | `auditor` | 22 | 只读入口 |
| 合规 | `compliance` | 7 | 合规事项 |
| 部门管理 | `lead1` | 4 | 成本报表仅显示产品研发部 |
| 客户管理 | `demo` | 8 | 组织概览和成员管理 |
| 客户成员 | `member` | 5 | 个人使用入口 |

登录检查涵盖 8 个身份和 10 次页面访问。菜单数仅对应本地样例授权。观测页显示 6,300 条合成计量数据，成本页显示试算值。它们不代表真实渠道质量、平台吞吐量或付款金额。

| 页面 | 桌面 | 窄屏 |
| --- | --- | --- |
| 模型用量观测 | [1440 px](screens/unified-insights-1440.png) | [390 px](screens/unified-insights-390.png) |
| 渠道 | [1440 px](screens/unified-channels-1440.png) | [390 px](screens/unified-channels-390.png) |
| 集成管理 | [1440 px](screens/unified-integrations-1440.png) | [390 px](screens/unified-integrations-390.png) |
| 成本与留存治理 | [1440 px](screens/unified-governance-1440.png) | [390 px](screens/unified-governance-390.png) |
| 部门成本报表 | [1440 px](screens/unified-cost-report-1440.png) | [390 px](screens/unified-cost-report-390.png) |
| 客户概览 | [1440 px](screens/unified-demo-1440.png) | [390 px](screens/unified-demo-390.png) |

## 仍需独立验收

实际供应商协议及价格、跨副本限流与故障回退、所有组件运行配置回读、全量请求与每次尝试的观测、真实企业身份源、会话回放与存储恢复、五库抽检校准、完整账期和财务回执仍需独立证据。没有真实支付、短信、邮件、付费模型交易或生产变更。
