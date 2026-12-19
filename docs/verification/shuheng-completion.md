# 枢衡 v1.9 业务核对与本机验证

2026-12-20 · 本地分支 `codex/shuheng-v19` · 变更基线 `98d9d1f` · 业务场景构建 `4e94f4a` · 最终说明与演示构建 `0f42c9b`

[打开本机体验指南](http://localhost:8890/demo) · [筛选 164 项及演示账号](shuheng-items.html) · [逐项核对与用例入口](shuheng-items.md) · [设计基线与验收索引](../proposals/shuheng-v1.9/matrix.md)

## 可以验收到哪一步

已核对 164 个功能编号、名称及优先级，并在 36 个页面逐一展开说明。仍有 79 项只实现了一部分，另有需联调、沙箱、外部验收和隔离项。现阶段适合本机业务走查，未达到全量生产交付条件。

| 优先级 | 条目 | 本地已验证路径 | 部分实现 | 接口兼容待联调 | 沙箱 | 外部验收 | 内部隔离 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| P0 | 59 | 29 | 22 | 5 | 2 | 1 | 0 |
| P1 | 78 | 18 | 48 | 5 | 5 | 2 | 0 |
| P2 | 27 | 5 | 9 | 0 | 3 | 0 | 10 |
| 共计 | 164 | 52 | 79 | 10 | 10 | 3 | 10 |

“本地”只对应核对表写明的业务路径。表内用例链接可用于查找相关场景，不能据此认定设计中的 43 个验收场景、每个失败分支和第三方链路全部通过。

## 先走一遍模型上架

1. 在[模型上架](http://localhost:8890/admin/catalog)选择员工登录，点击 `ops`。找到 `index-vector`，点击“配置上架”。这是本机模拟的向量渠道，已准备当前价目下的试跑与回读。
2. 在“商品定义”检查厂商、版本、能力、输入输出、上下文和目录展示。输入文本和输出向量需配套。重排模型使用查询文本、文档列表和相关性评分。
3. 在“供给与售价”核对价目、每百万 Token 价格、按次费和供给状态。演示授权单编号可填 `DEMO-2026-01`，不要填 API 密钥。无有效试跑、旧价目、过期凭据或证据变化会阻止发布。对话渠道还需要有效的正式验真。
4. 在“发布范围”填写变更说明及客户公告，选定展示对象和组织比例。点击“检查配置”后提交复核。要在公开广场查看请选公开且覆盖 100%。
5. 用独立浏览器会话登录 `admin2`，进入同一页的“待复核”。检查各步骤后复核发布或退回。用[模型广场](http://localhost:8890/models)核对客户可见内容。修改已发布版本时可对照线上值。
6. 下架须填公告和迁移方案。系统向近 90 天有用量或持有关联在订套餐的组织发站内通知。在架套餐还需指定有效替代套餐。剩余价值的自动折算和迁移仍缺。

| 原有操作 | 现在的入口与限制 |
| --- | --- |
| 给模型定价 | [价目表](http://localhost:8890/admin/price-books)维护版本、阶梯、汇率和成本。新模型定价不会触发自动上架 |
| 发布或回退渠道 | [渠道](http://localhost:8890/admin/channels)负责上游、限额、试跑、网关回读与流量灰度。商品页的覆盖比例只影响目录曝光 |
| 修改旧目录展示 | 存量记录暂时保留旧展示逻辑，编辑资料会直接影响其展示。逐个迁入受控发布后启用双人审核。隐藏和下架不会撤销已发令牌 |
| 配置商品形态 | 单模型、组合、套餐共用发布审核。组合需要已部署的组合别名及成员。套餐需要审批过的额度和授权模型。审核中的超额说明不能替代真实钱包扣减规则 |
| 管理客户与用量 | [门户客户](http://localhost:8890/admin/customer-management)管理业务组织及预算。[下游客户](http://localhost:8890/admin/downstream)管理独立引擎组织、团队、成员与限额，未合并两套身份或账本 |
| 配置模型访问 | 客户令牌、部门令牌、签发策略支持逐行选模型和填写私有别名。下游客户按模型填写请求数和 Token 限制，周期用数值和单位设置 |
| 查看说明及证据 | 授权页面顶部展开“操作说明”。业务配置采用表单、选择器和表格。验真采样、追踪和历史报告保留机器生成文件的导入，SDK 示例及审计文件保留协议格式 |

## 重点验证与未闭环条件

- **P0**　验证租户角色、双人应急访问、远程下线、令牌限制与轮换、组织成员失败重试、网关限流与路由、账本分录和对账挂起。还需完成四级预算及点数统一原子预占、产出阶段拆账、客户级正文采样、单钥告警送达与渠道恢复工单，跨厂商流式异常仍需联调。
- **P1**　验证商品发布、价目审批、部门分摊、试用与续费沙箱、合作应用核准、发票冲红和追踪。仍缺独立 gRPC、多模态全链路计费、组合执行及成员真实成本自动分摊、供应商实时余量和跨机恢复演练等。
- **P2**　验证本地小批文本、逐行进度及取消、维护公告和订阅等。关闭页面后的批次续跑、自动赔付、完整客户生命周期等仍缺。PRX 与 SUB 共 10 项继续隔离，能查看隔离情况不代表代理和订阅功能已建成。
- 基础设施与数据销毁按授权保持只读。弹性伸缩页使用模拟快照，真实集群可由[只读转换脚本](../../tools/cd/scaling_snapshot.py)提供快照。演示有意保留异常和缺成本样本，方便练习核对。
- 本轮未进行生产部署、真实扣款、短信或邮件投递和付费模型调用。演示页中的千帆与火山结果为历史记录，不能证明当前可用。现有数据库升级前应核对 `0039` 至 `0048` 迁移及存量目录，演示使用独立可重建库。

## 测试证据

| 验证 | 执行结果 | 范围 |
| --- | --- | --- |
| Python 单元、集成和契约 | 867 个不同用例通过 | `pytest -q -rs` 常规环境通过 861 项，跳过 6 项，产生 22 条警告。6 项在下两组独立环境通过 |
| [高可用脚本](../../tools/ci/ha-services.sh) | 4 项通过 | ClickHouse 副本迁移与 Valkey Sentinel 切换，仅验证单机容器 |
| [LiteLLM 管理契约](../../packages/contracts/tests/test_litellm_admin_contract.py) | 2 项通过 | 本机代理容器与隔离库，上游为模拟响应 |
| 前端白盒 | 16 个文件共 41 项通过 | Vitest、Vue 类型检查及生产构建通过。构建提示有超过 500 kB 的分块 |
| [浏览器黑盒](shuheng-scenarios.md) | 82 项通过 | 全量主套件按 27、30、23 个用例分组，另含白牌和独立应急登录各 1 项。最终统计去掉排错重跑 |
| [点击记录](shuheng-full-buttons.md) | 455 / 455 个业务模板位置触发 | 82 条轨迹共 1,928 次完成点击，包含登录、确认及重复操作。相同模板的多行、多权限共用编号 |
| [门户接口](shuheng-full-api.md) | 292 / 292 个操作观察到 2xx | 来源为浏览器页面网络记录，含自动加载和刷新。批量停用先模拟一次 503，再核实只重试失败项。业务判定看对应断言 |
| [本机说明检查](../../apps/portal_web/e2e/check-demo.mjs) | 36 页，164 / 164 项 | `admin` 28 页 142 项，`demo` 6 页 20 项，`compliance` 内容调阅 1 项，`lead1` 部门成本 1 项 |
| 静态检查 | 通过 | Ruff 检查及格式、mypy 按 CI 范围检查 430 个源文件、4 条依赖边界和生成 OpenAPI 一致性 |

最后一次调整仅涉及四项功能的说明与清单检查。重新执行前端类型检查、单测、构建和 36 页说明检查。

按钮清单涵盖应用 Vue 模板中的 `button`、`SButton`、`ActionDialog`，不含 UI 库内部控件。链接、选择框、不同数据行和角色组合需看具体用例。未把点击数或接口成功数计入 164 项的完成率。

## 本机页面实拍

| 页面 | 桌面 1440 | 手机 390 |
| --- | --- | --- |
| 上架目录 | [查看](screens/shuheng-completion/catalog-1440.png) | [查看](screens/shuheng-completion/catalog-390.png) |
| 商品定义 | [查看](screens/shuheng-completion/sku-1440.png) | [查看](screens/shuheng-completion/sku-390.png) |
| 供给与售价 | [查看](screens/shuheng-completion/admission-1440.png) | [查看](screens/shuheng-completion/admission-390.png) |
| 发布范围 | [查看](screens/shuheng-completion/release-1440.png) | [查看](screens/shuheng-completion/release-390.png) |
| 价目配置 | [查看](screens/shuheng-completion/prices-1440.png) | [查看](screens/shuheng-completion/prices-390.png) |
| 每日对账 | [查看](screens/shuheng-completion/closing-1440.png) | [查看](screens/shuheng-completion/closing-390.png) |
| 运行告警 | [查看](screens/shuheng-completion/alerts-1440.png) | [查看](screens/shuheng-completion/alerts-390.png) |
| 合作应用 | [查看](screens/shuheng-completion/partner-1440.png) | [查看](screens/shuheng-completion/partner-390.png) |
| 服务状态 | [查看](screens/shuheng-completion/status-1440.png) | [查看](screens/shuheng-completion/status-390.png) |
| 试用与对比 | [查看](screens/shuheng-completion/playground-1440.png) | [查看](screens/shuheng-completion/playground-390.png) |

## 复核方式

使用隔离的 PostgreSQL、Valkey 与 ClickHouse，连接变量见 [CI 浏览器任务](../../.github/workflows/ci.yml)。通过 `pnpm build` 生成常规演示构建。可单独使用以下命令生成带点击记录的测试构建和报告。脚本默认从仓库根目录开始，浏览器用户数据和原始轨迹只保存在本机受限临时目录中。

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
node apps/portal_web/e2e/check-demo.mjs
```

最后一条命令需要本机 8890 演示在运行。测试构建和普通演示构建要分开，切换回普通演示前再次运行 `pnpm build`。
