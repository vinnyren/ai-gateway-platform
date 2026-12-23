# 枢衡 AI 网关

模型 API 网关使用 LiteLLM 处理流量，Vue 3 与 FastAPI 提供统一管理工作台。员工和客户都从 `/admin` 进入，登录后按角色与业务范围加载功能。白牌通过品牌配置与模块开关适配。

## 文档

- [枢衡 v1.9 的 21 项联调与模型实测](docs/verification/integration21.md) · [前轮实现与验证](docs/verification/shuheng-completion.md) · [按优先级、角色筛选 164 项](docs/verification/shuheng-items.html) · [逐项范围与差距](docs/verification/shuheng-items.md) · [本机演示](http://localhost:8890/demo)

- [枢衡 v1.9 重构与升级](docs/proposals/shuheng-v1.9/README.md) · [164 项功能与验收索引](docs/proposals/shuheng-v1.9/matrix.md) · [测试与页面截图](docs/verification/shuheng-v19.md)
- [客户管理和共享预算](docs/customer-management.md) · [智能观测和护栏](docs/ops/lens-intelligence.md)

- [Gateway、Lens 与下游客户管理的功能矩阵、验收和部署边界](docs/verification/litellm-inheritance.md)
- [路由、缓存与限流](docs/deploy/routing.md) · [Lens 追踪、调查和评测](docs/ops/lens-developer.md) · [下游客户管理](docs/downstream-customers.md)

- [六项整改、演示入口与验收证据](docs/verification/six-remediation.md) · [千帆与火山 1214 实测](docs/verification/models.md)
- [统一平台代码复审与改造建议](docs/verification/unified-review.md) · [脚手架选型与升级顺序](docs/adr/0025-unified-workspace.md)
- [模型用量观测](docs/ops/model-insights.md) · [月度对账和留存复核](docs/ops/internal-governance.md) · [渠道协议](docs/cleanroom/channels.md)

- [开发技术方案 v1.3](docs/大模型API网关开发技术方案_20261213.md)
- [选型方案 v1.1](docs/大模型API网关运营与内控混合平台选型方案_20261213.md)
- [领域术语表](CONTEXT.md)：代码与文档统一使用其中的术语
- [架构决策记录](docs/adr/)
- [全平台复审与交付验证](docs/verification/delivery.md) · [功能与接口矩阵](docs/verification/api-matrix.md) · [界面规范](DESIGN.md)
- [净室规格](docs/cleanroom/)：触及计费敏感模块的 PR 必须链接
- 部署：[白牌实例](docs/deploy/whitelabel.md)、[主干 CD 配置](docs/deploy/cd.md)、[监控与告警](docs/ops/monitoring.md)

## 仓库结构

| 路径 | 内容 |
|------|------|
| `packages/domain` | `gw_domain`：纯领域逻辑（定价、金额、账务），禁止 IO |
| `packages/contracts` | `gw_contracts`：事件 schema 与跨进程契约 |
| `packages/gateway_ext` | `gateway_ext`：LiteLLM 进程内插件与许可守卫 |
| `apps/portal_api` | 门户 API（FastAPI） |
| `apps/portal_worker` | 结算、对账等后台任务 |
| `apps/portal_web` | 前端（Vue 3＋TypeScript＋Vite＋VeanUI，见 ADR-0014） |
| `deploy/litellm` | LiteLLM 派生镜像（官方镜像按 digest 锁定） |
| `deploy/compose` | 本地 / PoC 环境 |
| `tools/license_gate` | 许可门禁 |

## 本地开发

需要 [uv](https://docs.astral.sh/uv/)、Node 22 与 pnpm。

```bash
make sync
```

```bash
make check
```

`make check` 依次运行 lint（ruff、mypy、import-linter）、测试、许可门禁与前端构建，与 CI 一致。

门户的数据库测试需要一个 PostgreSQL 16（每个测试从已迁移的模板库克隆独立数据库）。
默认连接 `postgresql://postgres@localhost:5432/postgres`，可用 `PORTAL_TEST_ADMIN_URL` 覆盖；
连不上时这些测试会跳过，设置 `PORTAL_REQUIRE_DB=1` 则改为失败（CI 如此设置）。

`portal_worker` 与 `gateway_ext` 的部分测试需要 Valkey 和 ClickHouse，默认连接
`redis://localhost:6379/15` 和 `http://localhost:8123`，可用 `WORKER_TEST_VALKEY_URL`、
`WORKER_TEST_CLICKHOUSE_URL` 覆盖；连不上时跳过，设置 `WORKER_REQUIRE_SERVICES=1` 则改为失败（CI 如此设置）。
门户的成本报表测试也用这个 ClickHouse（受 `PORTAL_REQUIRE_DB` 约束）。
故障测试另需 `VALKEY_FAULT_TEST_URL` 指向无副本、以 `valkey-server --min-replicas-to-write 1` 启动的独立拒写实例。
不配置时仅跳过这项故障用例。不要在常规测试或演示库上设置该服务器级参数。

内容留存的测试还需要 S3 兼容对象存储（本地用 SeaweedFS：`weed server -s3 -s3.config=<鉴权配置>`），
默认 `http://localhost:8333`、访问密钥 `gw-access` / `gw-secret`，可用 `TEST_S3_URL`、
`TEST_S3_ACCESS_KEY`、`TEST_S3_SECRET_KEY` 覆盖。

LiteLLM Admin API 契约测试需要一个真实的 LiteLLM，设置 `LITELLM_CONTRACT_URL` 与
`LITELLM_CONTRACT_KEY` 后运行；CI 在派生镜像冒烟测试中执行。

启动本地环境（需要 Docker）：

```bash
make image
```

```bash
docker compose -f deploy/compose/docker-compose.yml up --build
```
