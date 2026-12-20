#!/usr/bin/env bash
# 单机隔离的 ClickHouse 复制和 Valkey Sentinel 功能测试。仅使用已有镜像。
set -euo pipefail
cd "$(dirname "$0")/../.."

ha_compose() {
  docker compose --project-name gw-delivery-ha --env-file /dev/null -f - "$@" <<'YAML'
networks:
  default:
    name: gw-delivery-ha-net

configs:
  keeper:
    content: |
      <clickhouse>
        <logger><level>warning</level><console>1</console></logger>
        <listen_host>0.0.0.0</listen_host>
        <keeper_server>
          <tcp_port>9181</tcp_port><server_id>1</server_id>
          <log_storage_path>/tmp/keeper/log</log_storage_path>
          <snapshot_storage_path>/tmp/keeper/snapshots</snapshot_storage_path>
          <raft_configuration>
            <server><id>1</id><hostname>keeper</hostname><port>9234</port></server>
          </raft_configuration>
        </keeper_server>
      </clickhouse>
  cluster:
    content: |
      <clickhouse>
        <logger><level>warning</level></logger>
        <background_schedule_pool_size>16</background_schedule_pool_size>
        <remote_servers replace="replace">
          <ha><shard>
            <internal_replication>true</internal_replication>
            <replica><host>ch1</host><port>9000</port></replica>
            <replica><host>ch2</host><port>9000</port></replica>
          </shard></ha>
        </remote_servers>
        <macros><shard>01</shard><replica from_env="CH_REPLICA"/></macros>
        <interserver_http_host from_env="CH_REPLICA"/>
        <zookeeper><node><host>keeper</host><port>9181</port></node></zookeeper>
      </clickhouse>

x-clickhouse: &clickhouse
  image: clickhouse/clickhouse-server:25.8
  pull_policy: never
  depends_on: [keeper]
  tmpfs: [/var/lib/clickhouse, /var/log/clickhouse-server]
  configs:
    - source: cluster
      target: /etc/clickhouse-server/config.d/ha.xml

x-valkey: &valkey
  image: valkey/valkey:9.2.2-alpine
  pull_policy: never
  tmpfs: [/data]

# 同一回环地址在宿主和 Valkey 网络命名空间中指向同一组端口。
# macOS 客户端无需直接访问 Docker 虚拟机内部 IP。
x-sentinel: &sentinel
  <<: *valkey
  network_mode: service:primary
  depends_on: [replica]
  command:
    - sh
    - -ec
    - |
      cat >/tmp/sentinel.conf <<EOF
      port $$PORT
      protected-mode no
      sentinel announce-ip 127.0.0.1
      sentinel monitor gateway 127.0.0.1 57711 2
      sentinel down-after-milliseconds gateway 5000
      sentinel failover-timeout gateway 15000
      EOF
      exec valkey-server /tmp/sentinel.conf --sentinel

services:
  keeper:
    image: clickhouse/clickhouse-server:25.8
    pull_policy: never
    hostname: keeper
    tmpfs: [/tmp/keeper]
    entrypoint: [clickhouse, keeper, --config-file=/tmp/keeper.xml]
    configs:
      - source: keeper
        target: /tmp/keeper.xml
  ch1:
    <<: *clickhouse
    hostname: ch1
    environment: [CH_REPLICA=ch1, CLICKHOUSE_SKIP_USER_SETUP=1]
    ports: ["127.0.0.1:57701:8123"]
  ch2:
    <<: *clickhouse
    hostname: ch2
    environment: [CH_REPLICA=ch2, CLICKHOUSE_SKIP_USER_SETUP=1]
    ports: ["127.0.0.1:57702:8123"]
  primary:
    <<: *valkey
    ports:
      - "127.0.0.1:57711-57712:57711-57712"
      - "127.0.0.1:57721-57723:57721-57723"
    command: >-
      valkey-server --port 57711 --protected-mode no --replica-announce-ip 127.0.0.1
      --repl-diskless-sync-delay 0 --save ""
  replica:
    <<: *valkey
    network_mode: service:primary
    command: >-
      valkey-server --port 57712 --protected-mode no --replica-announce-ip 127.0.0.1
      --repl-diskless-sync-delay 0 --save "" --replicaof 127.0.0.1 57711
  sentinel1:
    <<: *sentinel
    environment: [PORT=57721]
  sentinel2:
    <<: *sentinel
    environment: [PORT=57722]
  sentinel3:
    <<: *sentinel
    environment: [PORT=57723]
YAML
}

ha_export() {
  export CLICKHOUSE_TEST_REPLICA_URLS=http://127.0.0.1:57701,http://127.0.0.1:57702
  export CLICKHOUSE_TEST_CLUSTER=ha
  export VALKEY_TEST_SENTINEL_URL=redis+sentinel://127.0.0.1:57721,127.0.0.1:57722,127.0.0.1:57723/gateway/0
}

ha_ready() {
  if [[ $(ha_compose ps --status running --services | wc -l) -ne 8 ]]; then
    ha_compose ps --all >&2
    echo "请先运行 $0 up，确认全部 8 个测试容器在运行。" >&2
    return 1
  fi
  .venv/bin/python - <<'PY'
import os
import time

import httpx
import redis

def check_clickhouse():
    with httpx.Client(trust_env=False, timeout=3) as http:
        for url in os.environ["CLICKHOUSE_TEST_REPLICA_URLS"].split(","):
            sql = "SELECT count() FROM clusterAllReplicas('ha', system.one)"
            if http.post(url, content=sql).raise_for_status().text.strip() != "2":
                raise RuntimeError(f"{url} 还不能访问全部副本")
            keeper_sql = "SELECT name FROM system.zookeeper WHERE path='/'"
            http.post(url, content=keeper_sql).raise_for_status()


def check_valkey():
    masters = set()
    for port in (57721, 57722, 57723):
        with redis.Redis(host="127.0.0.1", port=port, socket_timeout=1) as client:
            client.execute_command("SENTINEL", "CKQUORUM", "gateway")
            state = client.sentinel_master("gateway")
            if state["num-other-sentinels"] != 2 or state["num-slaves"] != 1:
                raise RuntimeError(f"哨兵 {port} 还未发现全部节点")
            masters.add((state["ip"], state["port"]))
    if len(masters) != 1:
        raise RuntimeError(f"主节点尚未达成一致 {masters}")
    host, master = masters.pop()
    if host != "127.0.0.1" or master not in (57711, 57712):
        raise RuntimeError(f"主节点地址异常 {host}:{master}")
    follower = 57712 if master == 57711 else 57711
    with redis.Redis(host=host, port=follower, socket_timeout=1) as client:
        if client.info("replication").get("master_link_status") != "up":
            raise RuntimeError(f"副本 {follower} 尚未连上主节点 {master}")


deadline = time.monotonic() + 90
while True:
    try:
        check_clickhouse()
        check_valkey()
        break
    except (RuntimeError, httpx.HTTPError, redis.RedisError):
        if time.monotonic() >= deadline:
            raise
        time.sleep(1)
PY
}

ha_export
case "${1:-}" in
  up)
    ha_compose up -d --pull never
    ha_ready
    ;;
  env)
    ha_ready
    printf 'export CLICKHOUSE_TEST_REPLICA_URLS=%s\nexport CLICKHOUSE_TEST_CLUSTER=%s\nexport VALKEY_TEST_SENTINEL_URL=%s\n' \
      "$CLICKHOUSE_TEST_REPLICA_URLS" "$CLICKHOUSE_TEST_CLUSTER" "$VALKEY_TEST_SENTINEL_URL"
    ;;
  test)
    ha_ready
    WORKER_REQUIRE_SERVICES=1 .venv/bin/python -m pytest -q \
      packages/contracts/tests/test_clickhouse_migrate.py::test_replicated_migration_reaches_every_replica \
      packages/contracts/tests/test_clickhouse_migrate.py::test_refuses_when_another_replica_has_single_node_database \
      packages/contracts/tests/test_clickhouse_migrate.py::test_waits_until_configured_replicas_join \
      packages/contracts/tests/test_valkey.py::test_writes_survive_failover
    ha_ready
    ;;
  full-local)
    # Give DDL-heavy worker tests their own data directory and background pool.
    # Browser harnesses keep their original URL and cannot drop these databases.
    (
      scratch=$(mktemp -d)
      container=""
      cleanup_clickhouse() {
        if [[ -n "$container" ]]; then docker rm -f -v "$container" >/dev/null || true; fi
        rm -f "$scratch/pool.xml"
        rmdir "$scratch"
      }
      trap cleanup_clickhouse EXIT
      echo '<clickhouse><background_schedule_pool_size>16</background_schedule_pool_size></clickhouse>' > "$scratch/pool.xml"
      chmod 644 "$scratch/pool.xml"
      container=$(docker run --pull never --detach --publish 127.0.0.1::8123 \
        -e CLICKHOUSE_SKIP_USER_SETUP=1 --tmpfs /var/lib/clickhouse --tmpfs /var/log/clickhouse-server \
        --mount "type=bind,src=$scratch/pool.xml,dst=/etc/clickhouse-server/config.d/pool.xml,readonly" \
        clickhouse/clickhouse-server:25.8)
      WORKER_TEST_CLICKHOUSE_URL="http://$(docker port "$container" 8123/tcp)"
      export WORKER_TEST_CLICKHOUSE_URL
      deadline=$((SECONDS + 90))
      until curl --noproxy '*' --max-time 2 -sf "$WORKER_TEST_CLICKHOUSE_URL/ping" | grep -q '^Ok'; do
        if ((SECONDS >= deadline)); then echo '独立 ClickHouse 未就绪' >&2; exit 1; fi
        sleep 1
      done
      bash tools/ci/ha-services.sh full
    )
    ;;
  full)
    # Keep the two replicas and Keeper alive only for the files using them.
    # Other service tests run separately with the same deadlines and fixtures.
    : "${PORTAL_TEST_ADMIN_URL:?disposable PostgreSQL required}"
    : "${WORKER_TEST_VALKEY_URL:?disposable Valkey required}"
    : "${WORKER_TEST_CLICKHOUSE_URL:?disposable ClickHouse required}"
    : "${LITELLM_CONTRACT_URL:?disposable LiteLLM required}"
    : "${LITELLM_CONTRACT_KEY:?missing test proxy credential}"
    : "${TEST_S3_URL:?disposable S3 required}"
    : "${VALKEY_FAULT_TEST_URL:?dedicated fault-injection Valkey required}"
    .venv/bin/python - <<'PYTHON'
import os
import redis
with redis.from_url(os.environ["VALKEY_FAULT_TEST_URL"], socket_timeout=3) as fault:
    if fault.config_get("min-replicas-to-write").get("min-replicas-to-write") != "1":
        raise SystemExit("故障专用 Valkey 须独立启动，使用 --min-replicas-to-write 1 且无副本")
PYTHON
    if [[ -n $(ha_compose ps -aq) ]]; then
      echo "专用 HA 环境已被占用，保留已有容器。" >&2
      exit 1
    fi
    export PORTAL_REQUIRE_DB=1 WORKER_REQUIRE_SERVICES=1
    export LITELLM_LOCAL_MODEL_COST_MAP=True
    tests=(packages/contracts/tests/test_clickhouse_migrate.py packages/contracts/tests/test_valkey.py)
    run_suite() {
      .venv/bin/python -m pytest -q -rfs "$@" | awk '
        /^SKIPPED / { skipped=1 }
        { print; fflush() }
        END { if (skipped) exit 1 }
      '
    }
    (
      trap 'ha_compose down --volumes' EXIT
      ha_compose up -d --pull never
      ha_ready
      run_suite "${tests[@]}"
      ha_ready
    )
    unset CLICKHOUSE_TEST_REPLICA_URLS CLICKHOUSE_TEST_CLUSTER VALKEY_TEST_SENTINEL_URL
    # The contract proxy may be starting while Keeper and the replicas are torn down.
    # Container creation and an open socket do not imply a ready HTTP application.
    deadline=$((SECONDS + 120))
    until curl --noproxy '*' --silent --max-time 3 --output /dev/null --write-out '%{http_code}' \
      "${LITELLM_CONTRACT_URL%/}/health/liveliness" | grep -qx '200'; do
      if ((SECONDS >= deadline)); then
        echo 'LiteLLM 合约服务在 120 秒内未返回 HTTP 200，未执行依赖该实例的测试' >&2
        exit 1
      fi
      sleep 1
    done
    run_suite "${tests[@]/#/--ignore=}"
    ;;
  down) ha_compose down --volumes ;;
  *) echo "用法 $0 {up|env|test|full|full-local|down}" >&2; exit 2 ;;
esac
