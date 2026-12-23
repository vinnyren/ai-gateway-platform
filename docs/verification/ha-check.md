# 本地验证 ClickHouse 复制和 Valkey 切主

2026 年 12 月 19 日在同一台 macOS 主机上运行 8 个隔离容器，4 项契约测试全部通过。另将 3 项用量测试指向双副本 ClickHouse，均通过。本次覆盖复制、迁移保护和主动切主，未测试物理主机失效、Keeper 多数派丢失、跨机网络分区或生产容灾。

## 运行

在仓库根目录执行。需要可用的 Docker Compose、已安装项目测试依赖的 `.venv`，以及本机已有的 `clickhouse/clickhouse-server:25.8` 和 `valkey/valkey:9.2.2-alpine`。脚本使用 Compose 内联配置，禁止自动拉取镜像。本次使用 Docker Compose v5.7.1。

```sh
tools/ci/ha-services.sh up
tools/ci/ha-services.sh test
```

`up` 检查两个 ClickHouse 节点能互查并访问 Keeper，三个哨兵对主节点判断一致，副本复制链路已连通。`test` 运行下表中的 4 项测试，会触发一次真实的本地 Sentinel 切主，切换后再次检查复制链路。

| 检查项 | 本次结果 |
| --- | --- |
| 在副本一执行迁移，在副本二重跑并读回日汇总 | 迁移无重复，表使用复制引擎，数据可读 |
| 副本一有旧单机库，从副本二发起集群迁移 | 迁移被拒绝，副本二未创建同名库 |
| 声明 3 个副本但只有 2 个可见 | 拒绝迁移，按实际 2 副本配置重试成功 |
| 通过 Sentinel 连接并主动切主 | 首次由 57711 切到 57712，切换中和切换后写入未报错，原主节点恢复为副本 |

两台 ClickHouse 25.8.33.6 组成单分片双副本集群 `ha`，共用 1 个 Keeper。2 个 Valkey 数据节点和 3 个 Sentinel 共用一个 Docker 网络命名空间，各自监听独立端口。宿主和哨兵都能用同一回环地址访问数据节点。主节点可以在两端口之间切换，容器名只代表初始角色。测试没有验证切主时零数据丢失。

## 合入完整测试

保留原先的单机测试服务环境变量。以下命令额外导入 `CLICKHOUSE_TEST_REPLICA_URLS`、`CLICKHOUSE_TEST_CLUSTER` 和 `VALKEY_TEST_SENTINEL_URL`，用于启用原先按环境跳过的四个用例。在 Bash 或 Zsh 中运行。

```sh
source <(tools/ci/ha-services.sh env)
.venv/bin/python -m pytest -q
```

若另有隔离的 PostgreSQL、单机 Valkey 和 S3 测试存储，可在已导入上述变量的子 shell 中把 worker 用量测试指向双副本。下列组合已验证迁移幂等、同号结算重放、归档汇总及对象读回。

```sh
(
  export WORKER_REQUIRE_SERVICES=1
  export WORKER_TEST_CLICKHOUSE_CLUSTER="$CLICKHOUSE_TEST_CLUSTER"
  export WORKER_TEST_CLICKHOUSE_URL="${CLICKHOUSE_TEST_REPLICA_URLS%%,*}"
  .venv/bin/python -m pytest -q \
    apps/portal_worker/tests/test_usage_sink.py::test_migrations_are_idempotent \
    apps/portal_worker/tests/test_settlement.py::test_reused_call_id_keeps_both_charges_and_replay_uses_original_identity \
    apps/portal_worker/tests/test_usage_archive.py::test_archive_preserves_distinct_holds_and_indexes_only_settled_usage
)
```

## 清理

Compose 项目名为 `gw-delivery-ha`，专用网络为 `gw-delivery-ha-net`。宿主只发布 `127.0.0.1` 上的 57701–57702（ClickHouse HTTP）、57711–57712（Valkey）和 57721–57723（Sentinel）。若端口被占用，启动会失败。完成测试后执行以下命令，删除本项目的测试容器、数据卷和网络。

```sh
tools/ci/ha-services.sh down
unset CLICKHOUSE_TEST_REPLICA_URLS CLICKHOUSE_TEST_CLUSTER VALKEY_TEST_SENTINEL_URL
```
