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
docker build -f deploy/portal-web/Dockerfile -t <registry>/gateway-portal-web:<tag> .
```

门户前端镜像（`gateway-portal-web`）是非 root 的 nginx（`nginxinc/nginx-unprivileged`，监听 8080）提供的静态站点：
前端路由回退到 `index.html`，带哈希的 `/assets/` 长期缓存、`index.html` 不缓存，带 CSP 等安全响应头。
它与 portal-api 同域：Ingress 把 `ingress.portalHost` 的 `/api` 转给 portal-api，其余转给前端
（`portal.web.enabled: false` 可不部署前端）。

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
| `gateway-channel-kek` | `kek` | 渠道凭证（上游 API key）加密主密钥环 `id:base64(32 字节)`，与内容留存、实名分开 |
| `gateway-kyc` | `kek`、`digest-key` | 实名证件号加密主密钥环 `id:base64(32 字节)` 与去重摘要密钥（≥32 字节，上线后不可更换） |
| `gateway-idp-sync` | `client-secret` | staff realm `portal-sync` 客户端口令（离职断权同步只读用户目录；内置 Keycloak 导入 realm 时用作该客户端口令）。`portal.idpSync.enabled=false` 时不需要 |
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

对象存储里除内容桶（`contentStore.bucket`）外还要有用量明细归档桶（`contentStore.usageArchiveBucket`，
默认 `usage-archive`）：`archive-usage` 每月把过了留存期的 ClickHouse 用量明细归档到这里后删除分区。
凭据没有建桶权限时须预先建好。计量明细共留 10 年，归档桶的生命周期规则由运维配置（方案 11.3）。

迁移任务按 release 修订号命名，每次 `helm upgrade` 都会重跑（alembic 与 ClickHouse 迁移都幂等）；
portal-api 与 portal-worker 的 init 容器等门户库迁移到最新版本后才启动。

### 门户的中断预算与打散

portal-api、portal-web 与多副本的 portal-worker 各有一个 PodDisruptionBudget（`portal.pdb.maxUnavailable`，默认 1），
节点排空、集群升级时一次只驱逐一个副本；单副本组件（默认的 worker）不生成 PDB，否则排空会一直卡住。
三者按可用区、再按节点打散（`portal.topologySpread`，默认 `ScheduleAnyway`，单可用区集群照常调度）；
要求严格跨区时改为 `DoNotSchedule`，但可用区数须不少于副本数，否则多出的副本会 Pending。

### 可信代理跳数（令牌来源 IP 白名单）

令牌设了来源 IP 白名单时，网关从 `X-Forwarded-For` 链右侧跳过 `litellm.trustedProxyHops` 个可信代理取客户端 IP
（方案 5.17）。默认 1，对应 LiteLLM 前只有本 chart 的 Ingress；Ingress 前再有云负载均衡（且它追加
`X-Forwarded-For`）设 2。设小了调用方能伪造来源，设大了会取到代理地址、白名单失效。绕过代理直连 LiteLLM 的
请求链长不够，有白名单的令牌一律 403。未设白名单的令牌不受影响。前面有负载均衡、设 2 时，Ingress 控制器须在收到的
`X-Forwarded-For` 后追加而不是整段改写（ingress-nginx 需开 `use-forwarded-headers`），否则取到的是负载均衡地址。

### PostgreSQL 连接加密

- CNPG 模式下服务端拒绝一切未加密的 TCP 连接（`pg_hba` 首条用户规则 `hostnossl all all all reject`）。
- Keycloak 以 `sslmode=verify-full` 连接，用 CNPG 生成的 CA（Secret `<release>-gateway-platform-pg-ca`，
  只挂出 `ca.crt`）校验证书链与主机名；证书不对时 Keycloak 连不上库、无法就绪。
- LiteLLM 与门户按 `postgres.sslmode`（默认 `require`）加密，不校验证书。
- 外部 PostgreSQL：把服务端证书的 CA 放进 Secret 并配置 `postgres.external.caSecret`，Keycloak 即改用
  `verify-full`；未配置时按 `postgres.sslmode` 只加密。服务端是否拒绝明文连接由外部实例自己配置。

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

### ClickHouse 多副本

`clickhouse.operator.replicas`（默认 1；生产建议 2）：单分片，副本数大于 1 时 chart 另部署 ClickHouse
Keeper（`clickhouse.operator.keeper`，默认 3 节点，奇数），并把集群名 `default` 传给迁移任务与 worker
（`WORKER_CLICKHOUSE_CLUSTER`）。迁移任务据此以 `ON CLUSTER` 建 `Replicated` 引擎的 usage 库，表一律用
`Replicated*MergeTree`（库级设置禁止建非复制表），之后的建表与改表经库自动同步到所有副本。

- 读写都经 Service `clickhouse-<release>-gateway-platform-ch` 在副本间负载均衡；写入异步复制，一个副本
  下线不影响写入与报表（worker 失败即退避重试，用量事件留在 Valkey 流中不丢），恢复后自动追平。
- 报表在复制追平前可能从落后副本读到稍旧的数据（通常亚秒级）。
- Keeper 失去多数派时表转为只读，worker 写入失败并在流中积压，Keeper 恢复后继续消费。
- 外部实例（`clickhouse.mode=external`）为复制集群时，把 `clickhouse.external.cluster` 设为
  `remote_servers` 中的集群名，并提供 `{shard}`、`{replica}` 宏。

迁移任务检查集群里每个副本上 usage 库的引擎，与配置不一致（例如已有单副本数据后直接把 `replicas` 改为 2）
即拒绝，不会把数据写进非复制表；因此它要求全部副本在线（并等配置的副本数全部进入集群，首次部署时后启动的
副本也能建上库），有副本下线时 `helm upgrade` 的迁移任务会重试到副本恢复。副本的卷丢失重建后库也随之丢失，
再执行一次 `helm upgrade` 让迁移任务补建，复制库会自动从其他副本同步表与数据。

已有数据的单副本实例改多副本（停写期间插件照常发事件，事件在 Valkey 流中积压，不丢）。ClickHouse 只有
worker 写入，必须**先停 worker 再加副本**：新副本一进 Service，运行中的 worker 就可能把事件写进新副本上的
非复制表并确认，这些数据会在第 3 步随库删除而丢失。

1. 停写：`helm upgrade` 只设 `portal.worker.replicas: 0`（`--wait`），确认 worker Pod 已全部退出。
2. 再 `helm upgrade`，保持 worker 为 0 并设 `clickhouse.operator.replicas: 2`，等 Keeper 与新副本就绪
   （迁移任务会报拓扑不一致并持续重试，属预期）。
3. 在原副本（`chi-<chi>-default-0-0-0`）执行 `RENAME DATABASE usage TO usage_p1`；在其他副本执行
   `DROP DATABASE IF EXISTS usage`（worker 已停，这些副本上至多有 Operator 同步过来的空表结构）。
4. 迁移任务下次重试即在全部副本建好复制库表；确认任务完成后在任一副本执行
   `INSERT INTO usage.usage_event SELECT * FROM usage_p1.usage_event` 与 `usage_daily` 的同样语句。
5. `helm upgrade` 恢复 `portal.worker.replicas`，等流积压清零后在原副本 `DROP DATABASE usage_p1`。

## 5. 验证

`deploy/k8s/e2e/run.sh` 在 kind 上完整走一遍：装 Operator → 构建并加载镜像 → 部署（ClickHouse 2 副本＋
Keeper、Valkey Sentinel）→ `helm test` → 员工强制 2FA（真实登录流程：仅凭口令拿不到授权码）→ 离职断权（禁用 Keycloak 账号 → sync-staff 停用员工、吊销令牌、旧 key 被拒）→ 审计链尾锚定（写入对象锁定桶、删除被拒）→ 内容加密销毁演练 → 确认 PG 强制 TLS（Keycloak verify-full、明文连接被拒）→
触发一次 PG 全量备份到对象存储 → Valkey 主库切换 → 下线一个
ClickHouse 副本跑压测冒烟 → 副本恢复后比对两副本数据一致（用量明细、日汇总、审计日志）→ 审计日志已复制到 ClickHouse。CI 的「K8s 端到端（kind）」任务执行它。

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

- ClickHouse 为单分片（多副本见上），容量按单机规划；分片需要分布式表，未实现。
- LiteLLM 与门户到 PostgreSQL 只加密、不校验服务端证书（`sslmode=require`）。
