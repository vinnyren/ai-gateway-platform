# 平台 Helm chart

`gateway-platform` 部署数据面（LiteLLM 派生镜像）、门户（portal-api、portal-worker、迁移与维护任务）、
Valkey，以及有状态组件的 Operator 自定义资源（方案 11.2）。一个品牌一个 release（ADR-0003）。

## 1. 前置：Operator（每个集群一次）

```bash
deploy/k8s/operators/install.sh
```

安装 cert-manager、CloudNativePG＋Barman Cloud 插件、Altinity ClickHouse Operator、Keycloak Operator，版本固定在脚本里。
有状态组件改用外部实例时（`postgres.mode=external` 等）对应的 Operator 可以不装。

## 2. 镜像

```bash
uv build --all-packages -o dist/
docker build -f deploy/litellm/Dockerfile -t <registry>/gateway-litellm:<tag> .
docker build -f deploy/portal/Dockerfile  -t <registry>/gateway-portal:<tag> .
```

## 3. 密钥（部署前创建，chart 只引用）

| Secret（默认名） | 键 | 用途 |
|---|---|---|
| `gateway-litellm` | `master-key` | LiteLLM master key，门户投影也用它 |
| `gateway-db-portal` | `username`=`portal`、`password` | 门户库账号（basic-auth 类型） |
| `gateway-db-litellm` | `username`=`litellm`、`password` | LiteLLM 库账号 |
| `gateway-db-keycloak` | `username`=`keycloak`、`password` | Keycloak 库账号（`keycloak.enabled` 时） |
| `gateway-valkey` | `password` | Valkey 口令（内置 Sentinel 模式下哨兵也用它）；外部 Sentinel 的哨兵另有口令时再加一个键，填到 `secrets.valkey.sentinelPasswordKey` |
| `gateway-clickhouse` | `password` | ClickHouse 用户 `gateway` 的口令 |
| `gateway-content-kek` | `kek` | 内容留存主密钥环 `id:base64(32 字节)`（ADR-0016） |
| `gateway-content-s3` | `access-key`、`secret-key` | 内容留存对象存储 |
| `gateway-pg-backup-s3` | `access-key`、`secret-key` | PG 备份对象存储（`postgres.cnpg.backup.enabled` 时） |
| `gateway-langfuse` | `public-key`、`secret-key` | Langfuse 项目密钥（`langfuse.host` 非空时） |

- 使用 CNPG 时，数据库账号 Secret 必须是 `kubernetes.io/basic-auth` 类型，`username` 与角色名一致；它们同时是 CNPG 托管角色的口令来源。
- 数据库与 Valkey 口令会拼进连接串，只能用 URL 安全字符（例如 `openssl rand -hex 24`）。
- Keycloak 首个管理员由 Operator 生成在 `<release>-gateway-platform-kc-initial-admin`，接入企业 IdP 后应停用。

## 4. 安装

```bash
helm install gw deploy/helm/gateway-platform -n gateway -f my-values.yaml --wait --timeout 20m
helm test gw -n gateway
```

必填：`contentStore.endpoint`、`keycloak.hostname`（或关闭 Keycloak 并给 `portal.oidc.issuer`）、
`postgres.cnpg.backup.destinationPath`（或关闭备份）。完整可配项见 `gateway-platform/values.yaml`；
`ci/external-values.yaml` 是有状态组件全部用外部实例的示例。

迁移任务按 release 修订号命名，每次 `helm upgrade` 都会重跑（alembic 与 ClickHouse 迁移都幂等）；
portal-api 与 portal-worker 的 init 容器等门户库迁移到最新版本后才启动。

### Valkey 高可用

`valkey.mode`：

- `bundled`（默认）：单实例＋AOF，适合开发测试。Pod 重建期间限流协调与事件入队不可用。
- `sentinel`（生产推荐）：3 个 Pod，各含数据节点与哨兵；主库故障约 10 s 内自动切换。
- `external`：外部实例；配置 `valkey.external.sentinel.nodes` 与 `masterName` 时经 Sentinel 访问。

Sentinel 模式下所有客户端经哨兵发现主库，切换期间请求会变慢但不报错（客户端退避重试）；插件发布
事件后等 1 个从库确认（`valkey.publisherMinReplicas`），因此主库宕机不丢已确认的事件。须知：

- 新主库刚选出、从库尚未重连的约 1 s 内，`min-replicas-to-write` 会拒写；插件会重发，LiteLLM 的
  限流计数在这段时间可能各副本各自计数。设 `valkey.sentinel.minReplicasToWrite: 0` 可关闭，代价是
  网络分区时孤立的旧主库仍接受写入，切换后这些写入丢失。
- LiteLLM 的协调库客户端带熔断：切换期间连续失败会熔断，熔断期间限流与花费计数退回各副本本地计数
  （限流放大为副本数倍），直到恢复时间（`litellm.redisBreakerRecoverySeconds`，默认 10 s）后重新探测。
  实测切换完成后限流即恢复精确；LiteLLM 自带的默认值 60 s 会让切换后一分钟内限流不准。
- 主动切换请删除主库 Pod（优雅关闭会先等从库追平），不要用 `SENTINEL FAILOVER`：它不暂停旧主库写入，
  切换窗口内的写入会丢。
- 所有 Pod 同时重启时（如整个节点池重建），0 号 Pod 成为主库；若它之前是落后的从库，未复制到它的少量
  写入会丢失。

## 5. 验证

`deploy/k8s/e2e/run.sh` 在 kind 上完整走一遍：装 Operator → 构建并加载镜像 → 部署 → `helm test` →
触发一次 PG 全量备份到对象存储。CI 的「K8s 端到端（kind）」任务执行它。

## 6. 容量与压测

LiteLLM 每个 pod 单 worker，吃满一个核即饱和，CPU request 为 1 核、按 CPU 利用率 HPA 扩缩
（`litellm.autoscaling`，需要 metrics-server）。所需核数按压测报告的容量公式估算
（[`docs/perf/P1-loadtest-report.md`](../../docs/perf/P1-loadtest-report.md)）。

生产硬件上校准：用同一 chart 在**独立 namespace** 装一套压测 release，再运行

```bash
deploy/k8s/loadtest/run.sh -n gateway-loadtest -r lt -o results.jsonl
```

它部署假上游并运行 `tools/loadtest/suite.py`（场景表 `deploy/k8s/loadtest/scenarios.json`），输出各场景吞吐与时延、
多副本限流一致性、事件流积压。不要对生产 release 运行：压测产生的结算事件与调用内容会写进成本报表与内容留存。

## 已知限制（P1）

- ClickHouse 为单副本；多副本需 `Replicated*` 引擎＋Keeper。
- Keycloak 到 PostgreSQL 的连接未强制 TLS（集群内流量）。
- 门户前端（portal_web）镜像尚未纳入 chart。
