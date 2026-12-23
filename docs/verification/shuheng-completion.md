# 枢衡 v1.9 业务核对与本机验证

2026-12-20 · 本地分支 `codex/shuheng-v19` · 本轮基线 `cd45e5f` · 验证代码 `686d18b`

[本机体验指南](http://localhost:8890/demo) · [按账号和功能筛选](shuheng-items.html) · [164 项入口及说明](shuheng-items.md) · [112 项变更及测试](shuheng-delta.md) · [23 条流程和 43 个验收目标](shuheng-flows.md) · [设计基线](../proposals/shuheng-v1.9/matrix.md)

本页记录 21 项联调前的验收快照。最新结果、真实模型接入与演示入口见[21 项联调报告](integration21.md)。

## 前轮结果

原 79 项部分实现中，67 项补齐了清单列出的本地业务路径，12 项已具备本地适配或验证手段，仍要接真实系统联调。其余 33 项中，4 项进入本地验证范围，9 项待联调，8 项在沙箱验证，2 项需集群验收，10 项按内部实验隔离。按 P0、P1、P2 核对了设计文件的编号、名称、优先级和操作说明。

| 优先级 | 总数 | 本地路径 | 部分实现 | 接口兼容待联调 | 沙箱 | 集群外验 | 内部隔离 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P0 | 59 | 49 | 0 | 8 | 1 | 1 | 0 |
| P1 | 78 | 61 | 0 | 12 | 4 | 1 | 0 |
| P2 | 27 | 13 | 0 | 1 | 3 | 0 | 10 |
| 共计 | 164 | 123 | 0 | 21 | 8 | 2 | 10 |

“本地路径”指逐项清单中写明的业务范围。通过接口适配、本机沙箱或隔离演练的条目单列。43 个业务验收目标按流程列出了已有证据和剩余条件。浏览器测试没有穷举每组角色、数据和失败分支，也没有证明全部生产指标达标。

## 从同一个工作台体验

本机使用演示身份，无需密码。点击“员工登录”选择 `ops` 做渠道和商品操作，`admin` 查看完整管理菜单，`admin2` 做独立复核。财务、合规、部门主管、审计分别选 `finance`、`compliance`、`lead1`、`auditor`。客户点击“登录 / 注册”选择 `demo`。不同身份需要同时操作时分开使用浏览器会话。

| 想核对的业务 | 建议操作 |
| --- | --- |
| 业务入口与权限 | 从菜单搜索框输入功能编号，展开操作说明。也可在[清单](shuheng-items.html)选账号和编号直达。身份切换后只显示授权菜单 |
| 网关与限额 | 在[路由策略](http://localhost:8890/admin/routing)点击“编辑策略”，检查四级预算、标签选路、缓存、失败切换和降档约束。用[网关](http://localhost:8890/admin/gateway)预检协议字段 |
| 模型供应 | 从[渠道](http://localhost:8890/admin/channels)试跑、回读、查看余量和报价，核对验真、准入与复核。详见[供给核查步骤](supply-operations.md) |
| 安全与告警 | 在[内容审核](http://localhost:8890/admin/moderation)限定组织、令牌、模型及双向策略，测试后送审。在[运行中心](http://localhost:8890/admin/runtime)查看异常、工单、任务历史、值班和投递回执 |
| 成本与用量 | `lead1` 进入[部门成本](http://localhost:8890/admin/cost-report)，展开成本周报与月报，示例基准日选 2026-12-19。`demo` 从[我的账单](http://localhost:8890/admin/my/billing)核对试用、订阅和支付沙箱 |

业务配置用字段、选择器、开关和可增删的表格完成。无需手写 JSON。机器生成的样本、追踪证据、协议示例和下载文件保留原格式。基础设施变更和数据销毁只提供查看、核验及审计入口。

## 先走一遍模型上架

1. 在[模型上架](http://localhost:8890/admin/catalog)选择员工登录，点击 `ops`。找到 `index-vector`，点击“配置上架”。这是本机模拟的向量渠道，已准备当前价目下的试跑与回读。
2. 在“商品定义”检查厂商、版本、能力、输入输出、上下文和目录展示。输入文本和输出向量需配套。重排模型使用查询文本、文档列表和相关性评分。
3. 在“供给与售价”核对价目、每百万 Token 价格、按次费和供给状态。演示授权单编号可填 `DEMO-2026-01`，不要填 API 密钥。无有效试跑、旧价目、过期凭据或证据变化会阻止发布。对话渠道还需要有效的正式验真。
4. 在“发布范围”填写变更说明及客户公告，选定展示对象和组织比例。点击“检查配置”后提交复核。要在公开广场查看请选公开且覆盖 100%。
5. 用独立浏览器会话登录 `admin2`，进入同一页的“待复核”。检查各步骤后复核发布或退回。用[模型广场](http://localhost:8890/models)核对客户可见内容。修改已发布版本时可对照线上值。
6. 下架须填公告和迁移方案。系统向近 90 天有用量或持有关联在订套餐的组织发站内通知。在架套餐还需指定有效替代套餐。系统按剩余周期折算订阅价值，向客户列出替代价格和预计补差。原权益保留到期，由运营核对迁移，不会自动转账。

| 原有操作 | 现在的入口与限制 |
| --- | --- |
| 给模型定价 | [价目表](http://localhost:8890/admin/price-books)维护版本、阶梯、汇率和成本。新模型定价不会触发自动上架 |
| 发布或回退渠道 | [渠道](http://localhost:8890/admin/channels)负责上游、限额、试跑、网关回读与流量灰度。商品页的覆盖比例只影响目录曝光 |
| 修改旧目录展示 | 存量记录暂时保留旧展示逻辑，编辑资料会直接影响其展示。逐个迁入受控发布后启用双人审核。隐藏和下架不会撤销已发令牌 |
| 配置商品形态 | 单模型、组合、套餐共用发布审核。组合需要已部署的组合别名及成员。套餐需要审批过的额度和授权模型。审核中的超额说明不能替代真实钱包扣减规则 |
| 管理客户与用量 | [门户客户](http://localhost:8890/admin/customer-management)管理业务组织及预算。[下游客户](http://localhost:8890/admin/downstream)管理独立引擎组织、团队、成员与限额，未合并两套身份或账本 |
| 配置模型访问 | 客户令牌、部门令牌、签发策略支持逐行选模型和填写私有别名。下游客户按模型填写请求数和 Token 限制，周期用数值和单位设置 |
| 查看说明及证据 | 授权页面顶部展开“操作说明”。业务配置采用表单、选择器和表格。验真采样、追踪和历史报告保留机器生成文件的导入，SDK 示例及审计文件保留协议格式 |

## 验证范围与使用条件

- **P0**　覆盖协议规范化、共享熔断和断流计量、四级预算与点数套餐预占、账务结算、换钥断权、采样到期和分级告警。真实身份目录、凭证回读、供应商协议、内容检测及通知送达仍需对接。外部系统的传播时延和可用性尚未计时验收。
- **P1**　覆盖组合上架、成员顺序和实际产出分摊、准入抽检、调价灰度、双向审核、调阅取证、分级审批、成本订阅和恢复演练。组合执行限非流式文本对话。供应商报价和余量使用隔离样本，不代表实时余额。成本定期投递依赖 `notify-alerts` 调度，演示可查站内投递样本，未保持后台定时任务常驻。
- **P2**　覆盖异步批次、客户分层跟进、资源版本、合作应用与维护订阅等本地流程。语义缓存仍需在目标环境验证。PRX、SUB 共 10 项提供状态、离线演练和边界检查，未开启真实代理、账号接入或订阅转发。
- **部署与权限**　内容审核策略发布绑定申请人及同版本试验记录，有效期 30 分钟。网关强制双向策略启动检查由部署选项 `GATEWAY_REQUIRE_CONTENT_POLICY` 控制，Helm 的 `litellm.moderation.requirePolicy` 默认关闭。启用前先发布有效的双向策略。注册、邀请和支付的人机核验使用两分钟内有效的一次性算术题，仅供本机验证。
- **数据与外部系统**　演示库及隔离库已迁移到 `0057`，未在生产存量库演练升级或回滚。旧版 `0048` 之后含带字母后缀的迁移，应按迁移依赖顺序执行。未部署生产，未产生真实扣款、邮件、短信或付费模型调用。演示中的千帆和火山 1214 对比为历史记录。多活、伸缩需真实集群验收，演示使用模拟快照，可用[只读转换脚本](../../tools/cd/scaling_snapshot.py)处理集群观测快照。

## 测试证据

| 验证 | 结果 | 证据与口径 |
| --- | --- | --- |
| Python 单元、集成和契约 | 合计 955 个不同用例通过 | `pytest -q -rs` 主套件 949 通过，6 项因需要专用环境跳过，23 条警告。跳过的 6 项在下两组另跑通过 |
| [单机高可用演练](../../tools/ci/ha-services.sh) | 4 项通过 | ClickHouse 双副本 3 项，Valkey Sentinel 切换 1 项 |
| [LiteLLM 管理契约](../../packages/contracts/tests/test_litellm_admin_contract.py) | 2 项通过 | 真实 LiteLLM 容器及隔离数据库，模型上游为模拟响应 |
| 前端单元测试 | 16 个文件共 41 项通过 | Vitest、Vue 类型检查和生产构建通过。构建仍提示有超过 500 kB 的分块 |
| [浏览器黑盒](shuheng-scenarios.md) | 104 个场景通过 | 5 组独立主套件共 102 个，白牌和应急访问各 1 个。去除排错重跑 |
| [按钮位置](shuheng-full-buttons.md) | 576 / 576 触发 | 104 份浏览器轨迹共 2,372 次完成点击，含确认、登录、重复操作 |
| [门户接口](shuheng-full-api.md) | 364 / 364 观察到 2xx | 浏览器页面按 OpenAPI 方法和路径统计，包括加载和刷新，排除测试脚本直接请求 |
| [演示说明和直达](../../apps/portal_web/e2e/check-demo.mjs) | 36 页，说明与直达均为 164 / 164 | `admin` 28 页 141 项，`demo` 6 页 20 项，`compliance` 1 页 1 项，`lead1` 1 页 2 项。普通构建另以 `ops` 实测 `index-vector` 上架检查，未提交 |
| [恢复演练](ledger-restore.json) | 10 秒，分录差额 0 | [脚本](../../tools/ci/ledger-pitr.sh)使用 PostgreSQL 17 物理备份、校验和 WAL 回放。测试库写入 2 笔交易，恢复到指定时点后保留 1 笔、2 条分录。用时仅适用于隔离小库 |
| [MCP 客户端](../../tools/e2e/agent_mcp_sdk.py) | 发现并调用工具成功 | 使用 Python SDK 和受控模拟上游。未使用外部智能体服务 |
| 静态检查与部署模板 | 通过 | Ruff 检查与格式、mypy 按 CI 范围检查 507 个源文件、4 条依赖边界、许可清单、6 组 Helm lint 及强制审核选项渲染 |

按钮清单包括应用 Vue 模板的 `button`、`SButton` 和 `ActionDialog`，不含 UI 库内部控件。同一模板的数据行和角色共用编号。下拉选项、链接、键盘操作、权限组合及拒绝路径看各用例断言。接口响应和点击次数不直接代表业务验收通过率。

## 本机页面实拍

在 1440 × 940 和 390 × 844 两种视口使用本机演示账号截图。截图时页面宽度均未超出视口。

| 页面 | 桌面 1440 | 手机 390 |
| --- | --- | --- |
| 商品定义 | [查看](screens/v19-product-1440.png) | [查看](screens/v19-product-390.png) |
| 供给与售价 | [查看](screens/v19-supply-1440.png) | [查看](screens/v19-supply-390.png) |
| 发布范围及上架检查 | [查看](screens/v19-release-1440.png) | [查看](screens/v19-release-390.png) |
| 内控四级预算 | [查看](screens/v19-routing-1440.png) | [查看](screens/v19-routing-390.png) |
| 内容审核 | [查看](screens/v19-moderation-1440.png) | [查看](screens/v19-moderation-390.png) |
| 运行与任务 | [查看](screens/v19-tasks-1440.png) | [查看](screens/v19-tasks-390.png) |
| 客户账单 | [查看](screens/v19-billing-1440.png) | [查看](screens/v19-billing-390.png) |
| 部门成本报告 | [查看](screens/v19-cost-1440.png) | [查看](screens/v19-cost-390.png) |

## 复核方式

使用隔离的 PostgreSQL、Valkey 与 ClickHouse，连接变量见 [CI 浏览器任务](../../.github/workflows/ci.yml)。通过 `pnpm build` 生成常规演示构建。可单独使用以下命令生成带点击记录的测试构建和报告。脚本默认从仓库根目录开始，请仅在受限临时目录保留浏览器用户数据和原始轨迹。主套件也可按 `--shard=i/5` 分组，i 取 1 至 5。并行运行时给各组分配独立数据库、`E2E_PORT` 和 `E2E_VALKEY_URL`，汇总时传入所有分组的输出目录。

```bash
set -eu
out=$(mktemp -d)
cd apps/portal_web
PORTAL_BUTTON_COVERAGE=1 pnpm exec vite build
pnpm exec playwright test --trace on --output "$out/standard"
E2E_WHITE_LABEL=1 E2E_PORT=8791 pnpm exec playwright test --trace on --output "$out/brand"
E2E_RECOVERY=1 E2E_PORT=8792 pnpm exec playwright test --trace on --output "$out/recovery"
cd ../..
python tools/e2e/button_report.py apps/portal_web/dist/buttons.json "$out/standard" "$out/brand" "$out/recovery"
python tools/e2e/coverage_report.py "$out/standard" "$out/brand" "$out/recovery"
python tools/e2e/feature_report.py
node apps/portal_web/e2e/check-demo.mjs --links
```

最后一条命令需要本机 8890 演示在运行。测试构建和普通演示构建要分开，切换回普通演示前再次运行 `pnpm build`。
