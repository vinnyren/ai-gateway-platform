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
| `gateway-valkey` | `password` | Valkey 口令 |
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

## 5. 验证

`deploy/k8s/e2e/run.sh` 在 kind 上完整走一遍：装 Operator → 构建并加载镜像 → 部署 → `helm test` →
触发一次 PG 全量备份到对象存储。CI 的「K8s 端到端（kind）」任务执行它。

## 已知限制（P1）

- Valkey 为单主＋AOF；Sentinel 需要各客户端支持 Sentinel 发现。
- ClickHouse 为单副本；多副本需 `Replicated*` 引擎＋Keeper。
- Keycloak 到 PostgreSQL 的连接未强制 TLS（集群内流量）。
- 门户前端（portal_web）镜像尚未纳入 chart。
