# 枢衡 v1.9 验证记录

> 本文记录首轮构建。最新结果见[补充实现及测试](shuheng-completion.md)和[逐项核对](shuheng-items.md)。

2026-12-20 · 本地分支 `codex/shuheng-v19` · 应用代码 `f2338e5`

[体验指南](http://localhost:8890/demo) · [重构与升级](../proposals/shuheng-v1.9/README.md) · [业务与验收索引](../proposals/shuheng-v1.9/matrix.md) · [逐控件记录](shuheng-buttons.md) · [逐接口记录](shuheng-api.md)

## 结论与范围

当前构建可在本机演示。使用同一工作台，根据员工、组织成员及白牌配置裁剪入口。验证覆盖现有代码、门户操作和新流程。规划中的 164 项功能与 43 个验收场景仍需按业务逐条验收，不能用接口成功率推断业务交付率。

| 验证 | 本机结果 | 证据与边界 |
|---|---|---|
| Python 单元、集成和契约 | 795 个不同用例通过 | `pytest -q -rs` 常规环境 789 通过。另 6 个在专用环境执行，见下两行 |
| 高可用 | 4 通过，就绪检查通过 | [HA 脚本](../../tools/ci/ha-services.sh) 启动 ClickHouse 双副本与 Keeper、Valkey Sentinel，验证迁移与主从切换。只涉及一台机器 |
| LiteLLM | 2 个管理契约通过，另有两组端到端脚本通过 | 真实代理容器、隔离数据库和缓存。运行 [Gateway 资源](../../tools/e2e/gateway_contract.py) 与 [下游客户](../../tools/e2e/downstream_contract.py)。上游推理使用替身，门户的客户管理另有用例 |
| 前端 | Vitest 12 个文件共 26 项通过 | `pnpm test`、`pnpm build`，包含 Vue 类型检查和生产构建 |
| 浏览器黑盒 | 主套件 58 项通过，白牌 1 项通过，相关场景加测 7 项通过 | 66 条 Chromium 轨迹，含重复场景。加测覆盖成员编辑、目录、桌面与手机菜单、价目、套餐和渠道 |
| 点击与 API | 1,675 次完成点击。321 / 321 个业务模板位置触发，245 / 245 个门户操作收到 2xx | 相同控件清单下合并三次运行。仅计真实的按钮、SButton 和 ActionDialog 模板位置。接口只取浏览器页面的网络记录，加载和刷新也会发起请求 |
| 工程检查 | Ruff 检查与格式 397 个文件、mypy 354 个文件、导入边界 4 条均通过 | `python -m portal_api.openapi` 与前端提交的规范一致。Helm 使用 e2e 参数和 bundled Valkey 检查，0 项失败 |
| 交付清单 | 1440 与 390 两种宽度通过 | 离线 HTML 初始 8 项，v1.8 增量 9 项，全量 164 项，按优先级筛选分别为 59、78、27 项。校验按域过滤、组合搜索、清空和窄屏宽度 |

覆盖报告由 [button_report.py](../../tools/e2e/button_report.py) 和 [coverage_report.py](../../tools/e2e/coverage_report.py) 生成。可用 `PORTAL_BUTTON_COVERAGE=1` 构建测试前端，在独立的 [harness](../../tools/e2e/harness.py) 上运行 [浏览器场景](../../apps/portal_web/e2e/) 并开启 Playwright trace。传入同一构建的 `buttons.json` 和测试结果目录生成按钮报告，按同一批目录生成接口报告。保留汇总和截图，不入库会话、原始请求体或浏览器追踪文件。相同位置跨行、条件或权限只计一次，未穷举所有输入与角色组合。

常规环境最后一次运行用时 161.85 秒。首轮发现 LiteLLM 测试回调在解释器退出后仍尝试发布事件。隔离回调列表及用例发布器后，重新执行完整套件，退出日志无该异常。白牌验证使用与默认站点相同的前端构建并切换站点配置。

## 业务断言

- **网关配置**　[路由规则](../../apps/portal_api/tests/test_routing_policy.py)和[运行时](../../packages/gateway_ext/tests/test_routing_runtime.py)覆盖受控变更、权限与隔离。仿真是历史估算，不能替代多副本实测。
- **智能观测**　[门户信号](../../apps/portal_api/tests/test_lens.py)、[护栏](../../packages/gateway_ext/tests/test_lens_guard.py)和[追踪](../../packages/gateway_ext/tests/test_trace.py)覆盖证据、策略与追踪边界。测试中外部监控和通知使用隔离端点或替身。
- **客户组织**　[门户](../../apps/portal_api/tests/test_customer_management.py)、[映射同步](../../apps/portal_worker/tests/test_customer_management_sync.py)、[网关归因](../../packages/gateway_ext/tests/test_portal_customer_gate.py)和[浏览器](../../apps/portal_web/e2e/customer-management.e2e.ts)覆盖角色限制、组织与成员、标签预算和报表。管理员可编辑成员，财务可管理授权预算，财务视图无成员编辑入口。
- **计量**　[结算](../../apps/portal_worker/tests/test_settlement.py)及[套餐](../../apps/portal_worker/tests/test_plan_settlement.py)检查预扣、迟到、截断、重复回调和版本。点点仅影子换算，未启用独立资产实扣。

## 本地体验复核

浏览器打开 [工作台](http://localhost:8890/admin)，选择「员工登录」和 `admin`。审批另开无痕窗口选择 `admin2`。客户在「登录 / 注册」选择 `demo`、`monthly` 或 `member`。无需密码。演示为本机一次性数据，日期、样本数量和金额会随重新初始化变化。

| 工作台 | 桌面 1440 × 960 | 手机 390 × 844 | 本轮观察 |
|---|---|---|---|
| [工作概览](http://localhost:8890/admin/overview) | [桌面](screens/shuheng-v19/overview-1440.png) | [手机](screens/shuheng-v19/overview-390.png) | 近七天合成计量 6,300 次，点击日期进入当日用量分析 |
| [网关配置中心](http://localhost:8890/admin/routing) | [桌面](screens/shuheng-v19/routing-1440.png) | [手机](screens/shuheng-v19/routing-390.png) | 未接管时标明建议初始值，保留现场配置 |
| [智能观测](http://localhost:8890/admin/intelligence) | [桌面](screens/shuheng-v19/intelligence-1440.png) | [手机](screens/shuheng-v19/intelligence-390.png) | 选择 24 小时窗口查看 `swift-code` 异常与证据 |
| [客户管理](http://localhost:8890/admin/customer-management) | [桌面](screens/shuheng-v19/customer-management-1440.png) | [手机](screens/shuheng-v19/customer-management-390.png) | 云帆科技的[标签预算](screens/shuheng-v19/customer-budget-1440.png)和[用量筛选](screens/shuheng-v19/customer-report-1440.png)，`support` 返回 8 行汇总，已下载 CSV |
| [价目表](http://localhost:8890/admin/price-books) | [桌面](screens/shuheng-v19/price-books-1440.png) | [手机](screens/shuheng-v19/price-books-390.png) | v2 价目回放 62 条，原账 ¥3.25884，模拟 325.86 点，折合 ¥3.2586，尾差 0.0240 点 |

五个页面未检测到整页横向溢出、脚本异常或本轮演示请求错误。明细表可在自身区域左右滚动。用量图和客户结算分别使用分析库与账本样例，两个样本集不同。样例缺失上游成本时显示「未上报」。

## 发布限制

- 未触及生产、真实资金或真实付费推理。本轮未复测火山与千帆，既有对接记录见[模型验证](models.md)。
- 点数钱包、应急双人登录、全部护栏模式、多副本执行证明等尚需补齐，详见[未完成清单](../proposals/shuheng-v1.9/README.md#尚未完成的工作)。
- Python 依赖有 22 条弃用等警告，Vite 提示构建块超过 500 kB，Helm 建议增加图标。这些检查未阻止构建。
