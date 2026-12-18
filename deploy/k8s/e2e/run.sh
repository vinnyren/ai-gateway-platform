#!/usr/bin/env bash
# kind 端到端：装 Operator → 构建并加载镜像 → 部署平台 chart → helm test → PG 强制 TLS → PG 备份到对象存储 → Valkey 主库切换
# → ClickHouse 副本下线时的压测冒烟 → 副本追平；内部实验渠道（CLIProxyAPI）的专用节点、网络隔离与串联实测。
# 需要 docker、kind、kubectl、helm、uv；在仓库根目录执行：deploy/k8s/e2e/run.sh
# 环境变量：KEEP_CLUSTER=1 结束后保留集群；SKIP_BUILD=1 跳过镜像构建（镜像已存在时）。
set -euo pipefail

CLUSTER=${CLUSTER:-gw-e2e}
NS=gateway
RELEASE=gw
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
CHART="$REPO/deploy/helm/gateway-platform"

step() { echo; echo "==> $*"; }

diagnose() {
  echo; echo "==> 失败诊断"
  kubectl get pods -A -o wide || true
  kubectl describe nodes | sed -n "/Allocated resources/,/Events/p" || true
  kubectl -n "$NS" get events --sort-by=.lastTimestamp | tail -60 || true
  kubectl -n "$NS" get cluster,database,objectstore,backup,clickhouseinstallation,clickhousekeeperinstallation,keycloak,keycloakrealmimport -o wide || true
  for pod in $(kubectl -n "$NS" get pods -o name 2>/dev/null); do
    echo "---- $pod"
    kubectl -n "$NS" logs "$pod" --all-containers --tail=40 || true
  done
  # 协调库（Valkey）相关的完整日志：熔断、切换期间的报错常在 40 行之外
  for pod in $(kubectl -n "$NS" get pods -l app.kubernetes.io/component=litellm -o name 2>/dev/null); do
    echo "---- $pod（Redis/Sentinel 相关）"
    kubectl -n "$NS" logs "$pod" | grep -iE "redis|sentinel|breaker|valkey" | grep -v "^ " | cut -c1-240 \
      | uniq -c | tail -60 || true
  done
  kubectl -n cnpg-system logs deploy/barman-cloud --tail=40 || true
}

cleanup() {
  status=$?
  [ $status -ne 0 ] && diagnose
  if [ "${KEEP_CLUSTER:-0}" != "1" ]; then kind delete cluster --name "$CLUSTER" || true; fi
  exit $status
}

step "kind 集群 $CLUSTER（控制面跑平台；带污点的工作节点只给内部实验渠道）"
kind create cluster --name "$CLUSTER" --config "$HERE/kind.yaml" --wait 120s
trap cleanup EXIT
# 平台组件都跑在控制面节点上；工作节点的污点挡住除实验渠道以外的一切
kubectl taint nodes "$CLUSTER-control-plane" node-role.kubernetes.io/control-plane:NoSchedule-

if [ "${SKIP_BUILD:-0}" != "1" ]; then
  step "构建镜像"
  (cd "$REPO" && uv build --all-packages -o dist/ -q)
  docker build -q -f "$REPO/deploy/litellm/Dockerfile" -t gateway-litellm:e2e "$REPO"
  docker build -q -f "$REPO/deploy/portal/Dockerfile" -t gateway-portal:e2e "$REPO"
  docker build -q -f "$REPO/deploy/portal-web/Dockerfile" -t gateway-portal-web:e2e "$REPO"
fi
# 平台镜像只放控制面节点（实验节点用不到，也不该有）
kind load docker-image --name "$CLUSTER" --nodes "$CLUSTER-control-plane" \
  gateway-litellm:e2e gateway-portal:e2e gateway-portal-web:e2e
# 镜像已在 kind 节点里，删掉宿主机上的副本与构建缓存，给有状态组件的卷留出磁盘
if [ "${SKIP_BUILD:-0}" != "1" ]; then
  docker image rm gateway-litellm:e2e gateway-portal:e2e gateway-portal-web:e2e >/dev/null
  docker builder prune -af >/dev/null
fi

step "Operators"
"$REPO/deploy/k8s/operators/install.sh"

step "命名空间、测试对象存储与密钥"
kubectl create namespace "$NS"
kubectl -n "$NS" apply -f "$HERE/seaweedfs.yaml"
rand() { openssl rand -hex 20; }
secret() { kubectl -n "$NS" create secret generic "$@"; }
db_secret() {
  kubectl -n "$NS" create secret generic "$1" --type=kubernetes.io/basic-auth \
    --from-literal=username="$2" --from-literal=password="$(rand)"
}
secret gateway-litellm --from-literal=master-key="sk-e2e-$(rand)"
db_secret gateway-db-portal portal
db_secret gateway-db-litellm litellm
db_secret gateway-db-keycloak keycloak
secret gateway-valkey --from-literal=password="$(rand)"
secret gateway-clickhouse --from-literal=password="$(rand)"
secret gateway-content-kek --from-literal=kek="e2e:$(openssl rand -base64 32)"
secret gateway-channel-kek --from-literal=kek="e2e:$(openssl rand -base64 32)"
secret gateway-kyc --from-literal=kek="e2e:$(openssl rand -base64 32)" --from-literal=digest-key="$(rand)$(rand)"
secret gateway-idp-sync --from-literal=client-secret="$(rand)"
for name in gateway-content-s3 gateway-pg-backup-s3; do
  secret "$name" --from-literal=access-key=e2e-access --from-literal=secret-key=e2e-secret-key
done
kubectl -n "$NS" rollout status deploy/seaweedfs --timeout=300s
# weed shell 经 gRPC（master 19333、filer 18888）操作，在 pod 内执行最简单；filer 就绪前会失败，重试
for i in $(seq 1 30); do
  if kubectl -n "$NS" exec deploy/seaweedfs -- sh -c \
      "printf 's3.bucket.create -name content\ns3.bucket.create -name pg-backup\n' | weed shell -master=localhost:9333" \
      && kubectl -n "$NS" exec deploy/seaweedfs -- sh -c "echo s3.bucket.list | weed shell -master=localhost:9333" | grep -q pg-backup; then
    break
  fi
  [ "$i" = 30 ] && { echo "建桶失败"; exit 1; }
  sleep 5
done

step "内部实验命名空间：CLIProxyAPI 配置与假上游（ADR-0018）"
EXP_NS=gateway-experiment
CPA="$RELEASE-gateway-platform-cliproxyapi"
CPA_KEY="cpa-e2e-$(rand)"
kubectl create namespace "$EXP_NS"
kubectl label namespace "$EXP_NS" pod-security.kubernetes.io/enforce=restricted
kubectl -n "$EXP_NS" create secret generic gateway-cliproxyapi --from-file=config.yaml=/dev/stdin <<YAML
config-version: 8
server:
  host: ""
  port: 8317
  discovery: { enabled: false }
management:
  allow-remote: false
  secret-key: ""
  disable-control-panel: true
access:
  api-keys: ["$CPA_KEY"]
api-keys:
  openai-compatibility:
    - name: e2e-upstream
      base-url: http://e2e-fake-openai.$EXP_NS.svc:9000/v1
      keys: [{ api-key: "upstream-$(rand)" }]
      models: [{ name: fake-claude, alias: claude-sonnet-4-5 }]
oauth:
  auth-dir: /data/auths
observability:
  logs: { request-log: false }
usage:
  usage-statistics-enabled: false
YAML
kubectl -n "$EXP_NS" create configmap e2e-fake-openai --from-file="$HERE/fake_openai.py"
kubectl -n "$EXP_NS" apply -f "$HERE/experiment-upstream.yaml"

step "部署平台 chart"
helm install "$RELEASE" "$CHART" -n "$NS" -f "$HERE/values-e2e.yaml" --wait --timeout 20m
kubectl -n "$NS" wait --for=condition=Ready "cluster/$RELEASE-gateway-platform-pg" --timeout=600s
kubectl -n "$NS" wait --for=condition=complete job -l app.kubernetes.io/component=migrate-clickhouse --timeout=600s
kubectl -n "$NS" wait --for=condition=Ready "keycloak/$RELEASE-gateway-platform-kc" --timeout=600s
kubectl -n "$NS" wait --for=condition=Done "keycloakrealmimport/$RELEASE-gateway-platform-kc-staff" --timeout=600s
kubectl -n "$NS" wait --for=condition=Done "keycloakrealmimport/$RELEASE-gateway-platform-kc-customer" --timeout=600s

step "helm test"
helm test "$RELEASE" -n "$NS" --logs --timeout 5m

step "员工强制 2FA：仅凭口令拿不到授权码，必须绑定并输入 TOTP"
KC="$RELEASE-gateway-platform-kc"
kc_admin_user=$(kubectl -n "$NS" get secret "$KC-initial-admin" -o jsonpath='{.data.username}' | base64 -d)
kc_admin_password=$(kubectl -n "$NS" get secret "$KC-initial-admin" -o jsonpath='{.data.password}' | base64 -d)
# 在门户 API 的 Pod 里跑（镜像自带 httpx，网络上本就要访问 Keycloak 取 JWKS）。
# 浏览器探针共用 kc_browser.py，逐个拷进 Pod 的 /tmp/e2e
api="deploy/$RELEASE-gateway-platform-portal-api"
for f in kc_browser.py staff_2fa_probe.py customer_signup_probe.py; do
  kubectl -n "$NS" exec -i "$api" -- sh -c "mkdir -p /tmp/e2e && cat > /tmp/e2e/$f" < "$HERE/$f"
done
kubectl -n "$NS" exec "$api" -- python /tmp/e2e/staff_2fa_probe.py \
  "http://$KC-service:8080" "$kc_admin_user" "$kc_admin_password" "http://portal.e2e.local/callback"

step "客户自助注册：customer realm 注册登录 → 组织待开户 → 没有员工侧权限"
kubectl -n "$NS" exec "$api" -- python /tmp/e2e/customer_signup_probe.py \
  "http://$KC-service:8080" "$kc_admin_user" "$kc_admin_password" "http://portal.e2e.local/callback" \
  "http://localhost:8000"

step "离职断权：Keycloak 禁用员工 → sync-staff 停用员工、吊销令牌、删除 LiteLLM key"
leaver=$(kubectl -n "$NS" exec -i "$api" -- python - setup \
  "http://$KC-service:8080" "$kc_admin_user" "$kc_admin_password" < "$HERE/offboarding_probe.py")
kubectl -n "$NS" create job --from="cronjob/$RELEASE-gateway-platform-sync-staff" e2e-sync-staff
kubectl -n "$NS" wait --for=condition=complete job/e2e-sync-staff --timeout=300s \
  || { kubectl -n "$NS" logs job/e2e-sync-staff; exit 1; }
kubectl -n "$NS" logs job/e2e-sync-staff | tail -3
# shellcheck disable=SC2086  # 「员工 id key」两个参数
kubectl -n "$NS" exec -i "$api" -- python - check $leaver < "$HERE/offboarding_probe.py"

step "内部实验渠道：专用节点、网络隔离、串联实测（门户渠道 → LiteLLM → CLIProxyAPI → 上游）与授权隔离"
kubectl -n "$EXP_NS" rollout status deploy/e2e-fake-openai --timeout=300s
kubectl -n "$EXP_NS" rollout status "deploy/$CPA" --timeout=300s
cpa_node=$(kubectl -n "$EXP_NS" get pod -l app.kubernetes.io/component=cliproxyapi -o jsonpath='{.items[0].spec.nodeName}')
[ "$cpa_node" = "$CLUSTER-worker" ] || { echo "CLIProxyAPI 不在专用节点上：$cpa_node"; exit 1; }
others=$(kubectl get pods -A --field-selector "spec.nodeName=$CLUSTER-worker" -o jsonpath='{range .items[*]}{.metadata.namespace}{"\n"}{end}' \
  | grep -vxE "$EXP_NS|kube-system" || true)
[ -z "$others" ] || { echo "专用节点上有实验命名空间以外的 Pod：$others"; exit 1; }
echo "专用节点：CLIProxyAPI 在 $cpa_node，节点上没有平台的其他 Pod"
cpa_svc="$CPA.$EXP_NS.svc"
tcp_from_cpa() {  # tcp_from_cpa <host> <port>：在 CLIProxyAPI 的 Pod 里试连
  kubectl -n "$EXP_NS" exec "deploy/$CPA" -- timeout 3 bash -c "</dev/tcp/$1/$2" 2>/dev/null
}
tcp_from_cpa e2e-fake-openai 9000 || { echo "CLIProxyAPI 连不上放行的上游"; exit 1; }
for target in "$RELEASE-gateway-platform-portal-api.$NS.svc 8000" "$RELEASE-gateway-platform-pg-rw.$NS.svc 5432" \
    "$RELEASE-gateway-platform-valkey-headless.$NS.svc 6379" "seaweedfs.$NS.svc 8333" "kubernetes.default.svc 443"; do
  # 先确认名字解析得到（DNS 是放行的），连不上才说明是网络策略挡住的
  kubectl -n "$EXP_NS" exec "deploy/$CPA" -- getent hosts "${target% *}" >/dev/null \
    || { echo "解析不到 ${target% *}"; exit 1; }
  # shellcheck disable=SC2086  # 「主机 端口」两个参数
  if tcp_from_cpa $target; then echo "CLIProxyAPI 能连到 $target，出站隔离失效"; exit 1; fi
done
echo "出站隔离：CLIProxyAPI 只连得上放行的上游，连不上门户、数据库、Valkey、对象存储与 API Server"
# 入站：门户 API 的 Pod（与 LiteLLM 同命名空间、非 LiteLLM）连不上 CLIProxyAPI
if kubectl -n "$NS" exec "$api" -- python -c \
    "import socket; socket.create_connection(('$cpa_svc', 8317), timeout=3)" 2>/dev/null; then
  echo "门户 API 能连到 CLIProxyAPI，入站隔离失效"; exit 1
fi
kubectl -n "$NS" exec "deploy/$RELEASE-gateway-platform-litellm" -- python -c \
  "import socket; socket.create_connection(('$cpa_svc', 8317), timeout=3)" \
  || { echo "LiteLLM 连不上 CLIProxyAPI"; exit 1; }
echo "入站隔离：只有 LiteLLM 连得上 CLIProxyAPI"
kubectl -n "$NS" exec -i "$api" -- python - "http://$cpa_svc:8317" "$CPA_KEY" < "$HERE/experiment_probe.py"
for task in project-channels experiment-guard; do
  kubectl -n "$NS" create job --from="cronjob/$RELEASE-gateway-platform-$task" "e2e-$task"
  kubectl -n "$NS" wait --for=condition=complete "job/e2e-$task" --timeout=300s \
    || { kubectl -n "$NS" logs "job/e2e-$task"; exit 1; }
  kubectl -n "$NS" logs "job/e2e-$task" | tail -2
done

step "审计链尾锚定：anchor-audit 校验审计链后把链尾写入对象锁定桶，锁定期内删不掉"
kubectl -n "$NS" create job --from="cronjob/$RELEASE-gateway-platform-anchor-audit" e2e-anchor-audit
kubectl -n "$NS" wait --for=condition=complete job/e2e-anchor-audit --timeout=300s \
  || { kubectl -n "$NS" logs job/e2e-anchor-audit; exit 1; }
kubectl -n "$NS" logs job/e2e-anchor-audit | tail -2
kubectl -n "$NS" exec -i "$api" -- python - < "$HERE/audit_anchor_probe.py"

step "账本自洽对账：reconcile-ledger 余额缓存与分录一致、借贷平衡"
kubectl -n "$NS" create job --from="cronjob/$RELEASE-gateway-platform-reconcile-ledger" e2e-reconcile-ledger
kubectl -n "$NS" wait --for=condition=complete job/e2e-reconcile-ledger --timeout=300s \
  || { kubectl -n "$NS" logs job/e2e-reconcile-ledger; exit 1; }
kubectl -n "$NS" logs job/e2e-reconcile-ledger | tail -1

step "留存清理：prune-usage-records、prune-moderation-events、archive-usage 在真实环境里能跑通"
# 刚部署的环境里没有过期数据：只验证三个 CronJob 的配置、权限与连接（逻辑由单元测试覆盖）
for task in prune-usage-records prune-moderation-events archive-usage; do
  kubectl -n "$NS" create job --from="cronjob/$RELEASE-gateway-platform-$task" "e2e-$task"
  kubectl -n "$NS" wait --for=condition=complete "job/e2e-$task" --timeout=300s \
    || { kubectl -n "$NS" logs "job/e2e-$task"; exit 1; }
  kubectl -n "$NS" logs "job/e2e-$task" | tail -1
done

step "通知：notify-alerts 阈值提醒写站内信与发件箱，send-sms、send-email 在真实环境里能跑通（e2e 未配短信厂商与 SMTP：待发通知记为 skipped，Job 成功）"
for task in notify-alerts send-sms send-email; do
  kubectl -n "$NS" create job --from="cronjob/$RELEASE-gateway-platform-$task" "e2e-$task"
  kubectl -n "$NS" wait --for=condition=complete "job/e2e-$task" --timeout=300s \
    || { kubectl -n "$NS" logs "job/e2e-$task"; exit 1; }
  kubectl -n "$NS" logs "job/e2e-$task" | tail -1
done

step "内容加密销毁演练：真实调用留存 → 可解密 → shred-content 演练 → 密钥销毁、对象删除、入审计"
kubectl -n "$NS" exec -i "$api" -- python - < "$HERE/content_shred_drill.py"

step "PostgreSQL 强制 TLS：Keycloak 以 verify-full 连接，未加密连接被服务端拒绝"
PG="$RELEASE-gateway-platform-pg"
primary=$(kubectl -n "$NS" get cluster "$PG" -o jsonpath='{.status.currentPrimary}')
# Keycloak 已就绪且配置为 verify-full，说明证书链与主机名校验通过（校验失败它连不上库、起不来）
kubectl -n "$NS" get pod "$RELEASE-gateway-platform-kc-0" -o jsonpath='{.spec.containers[0].env}' \
  | grep -q 'sslmode=verify-full' || { echo "Keycloak 未配置 verify-full"; exit 1; }
sessions=$(kubectl -n "$NS" exec "$primary" -c postgres -- psql -At -c \
  "SELECT count(*) FILTER (WHERE s.ssl) || '/' || count(*) FROM pg_stat_activity a
   JOIN pg_stat_ssl s USING (pid) WHERE a.usename = 'keycloak'")
echo "Keycloak 会话（TLS/全部）：$sessions"
case "$sessions" in 0/*|*/0) echo "Keycloak 没有走 TLS 的会话"; exit 1 ;; esac
[ "${sessions%/*}" = "${sessions#*/}" ] || { echo "Keycloak 有未加密会话"; exit 1; }
plain=$(kubectl -n "$NS" exec "$primary" -c postgres -- \
  psql -w "host=$PG-rw user=keycloak dbname=keycloak sslmode=disable" -c "SELECT 1" 2>&1 || true)
echo "$plain" | grep -q "no encryption" || { echo "未加密连接没有被拒绝：$plain"; exit 1; }
echo "未加密连接被拒绝"

step "PG 全量备份到对象存储（Barman Cloud 插件）"
kubectl -n "$NS" apply -f - <<YAML
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  name: e2e-backup
spec:
  cluster: { name: $RELEASE-gateway-platform-pg }
  method: plugin
  pluginConfiguration:
    name: barman-cloud.cloudnative-pg.io
YAML
kubectl -n "$NS" wait --for=jsonpath='{.status.phase}'=completed backup/e2e-backup --timeout=600s
kubectl -n "$NS" get backup e2e-backup -o jsonpath='{.status.phase} {.status.beginWal}..{.status.endWal}{"\n"}'

step "Valkey 主库切换：主库失去响应 → Sentinel 选出新主库 → 旧主库恢复后被降为从库"
# 用 CLIENT PAUSE 让主库对所有客户端（含哨兵的 PING）无响应，切换过程是确定的。
# 删除 Pod 也会切换，但 Pod 若在 down-after 之内重建，会直接以原主库身份回来，不发生切换
STS="$RELEASE-gateway-platform-valkey"
vcli() {  # vcli <pod> <container> <valkey-cli 参数...>
  pod=$1; container=$2; shift 2
  kubectl -n "$NS" exec "$pod" -c "$container" -- sh -c 'REDISCLI_AUTH="$VALKEY_PASSWORD" valkey-cli "$@"' _ "$@"
}
valkey_master() { vcli "$1" sentinel -p 26379 --raw sentinel get-master-addr-by-name gateway | head -n 1 | cut -d. -f1; }
old_master=$(valkey_master "$STS-0")
echo "当前主库：$old_master"
case "$old_master" in "$STS"-*) ;; *) echo "未取得主库"; exit 1 ;; esac
witness="$STS-0"; [ "$old_master" = "$witness" ] && witness="$STS-1"
vcli "$old_master" valkey client pause 30000 all
new_master=""
for i in $(seq 1 30); do
  new_master=$(valkey_master "$witness" || true)
  [ -n "$new_master" ] && [ "$new_master" != "$old_master" ] && break
  sleep 2
done
[ -n "$new_master" ] && [ "$new_master" != "$old_master" ] || { echo "Sentinel 未选出新主库"; exit 1; }
echo "新主库：$new_master"
role=""
for i in $(seq 1 60); do
  role=$(vcli "$old_master" valkey info replication | tr -d '\r' | grep '^role:' || true)
  [ "$role" = "role:slave" ] && break
  sleep 2
done
[ "$role" = "role:slave" ] || { echo "$old_master 未被降为从库：$role"; exit 1; }
echo "$old_master 已降为从库"
# 切换后的冒烟即验证：LiteLLM 协调库（限流）、插件发布与 worker 消费都已跟随新主库

step "ClickHouse 下线一个副本：随后的压测冒烟写入不中断"
# 直接把副本 1 的 StatefulSet 缩到 0（删 Pod 会被立即重建）；Service 只剩副本 0
CHI="$RELEASE-gateway-platform-ch"
CH0="chi-$CHI-default-0-0-0"
CH1_STS="chi-$CHI-default-0-1"
chq() {  # chq <pod> <SQL>：Pod 内本地 default 用户
  kubectl -n "$NS" exec "$1" -c clickhouse -- clickhouse-client -q "$2"
}
engine=$(chq "$CH0" "SELECT engine FROM system.tables WHERE database = 'usage' AND name = 'usage_event'")
[ "$engine" = "ReplicatedReplacingMergeTree" ] || { echo "usage_event 不是复制表：$engine"; exit 1; }
before=$(chq "$CH0" "SELECT count() FROM usage.usage_event")
kubectl -n "$NS" scale statefulset "$CH1_STS" --replicas=0
kubectl -n "$NS" wait --for=delete "pod/$CH1_STS-0" --timeout=180s

step "压测工具冒烟：假上游 → LiteLLM → 插件 → 事件流 → worker，以及多副本限流一致性"
# 2 vCPU 的 runner 上只验证压测链路可用，不看性能数字
UPSTREAM_REPLICAS=1 UPSTREAM_WORKERS=1 UPSTREAM_CPU=10m LOADGEN_CPU=10m JOB_TIMEOUT=900 \
  SUITE_ARGS="--keys 10 --teams 2 --ratelimit-rpm 20 --ratelimit-keys 4 --drain-timeout 120" \
  "$REPO/deploy/k8s/loadtest/run.sh" -n "$NS" -r "$RELEASE" \
  -s "$REPO/deploy/k8s/loadtest/scenarios-smoke.json" -o /tmp/loadtest-smoke.jsonl
python3 - /tmp/loadtest-smoke.jsonl <<'PY'
import json, sys
rows = [json.loads(line) for line in open(sys.argv[1])]
scenarios = [r for r in rows if r["kind"] == "scenario"]
assert len(scenarios) == 2 and all(r["ok"] > 0 and r["error_rate"] == 0 for r in scenarios), scenarios
assert any(r["kind"] == "ratelimit" and r["passed"] for r in rows), rows
usage = [r for r in rows if r["kind"] == "backlog" and r["stream"] == "usage_events" and r.get("group")]
assert usage and all(not r["lag_now"] and not r["pending_now"] for r in usage), usage  # worker 已消费完结算事件
print("压测冒烟通过")
PY

step "ClickHouse 副本恢复后追平"
# 冒烟期间副本 1 一直不在（Operator 不会自行拉起），写入全落在副本 0
[ "$(kubectl -n "$NS" get statefulset "$CH1_STS" -o jsonpath='{.spec.replicas}')" = "0" ] \
  || { echo "冒烟期间副本 1 被拉起，未覆盖副本下线"; exit 1; }
written=$(chq "$CH0" "SELECT count() FROM usage.usage_event")
[ "$written" -gt "$before" ] || { echo "副本下线期间无新用量写入：$before → $written"; exit 1; }
# 副本 1 仍下线时重算日汇总，usage_daily 也有需要追平的写入
kubectl -n "$NS" exec "deploy/$RELEASE-gateway-platform-portal-worker" -- \
  python -m portal_worker rollup-usage --since "$(date -u -d '-2 days' +%F)"
daily=$(chq "$CH0" "SELECT count() FROM usage.usage_daily FINAL")
[ "$daily" -gt 0 ] || { echo "日汇总为空"; exit 1; }
kubectl -n "$NS" scale statefulset "$CH1_STS" --replicas=1
kubectl -n "$NS" wait --for=condition=Ready "pod/$CH1_STS-0" --timeout=300s
# worker 的日汇总会周期性重写 usage_daily，单次比对可能撞上写入，故重试几轮
for table in usage_event usage_daily audit_log; do
  same=false
  for i in $(seq 1 10); do
    chq "$CH1_STS-0" "SYSTEM SYNC REPLICA usage.$table"
    # 整行转字符串再哈希：cityHash64(*) 遇到 NULL 列整行得 NULL，sum 会把这些行跳过
    digest="SELECT count(), sum(cityHash64(toString(tuple(*)))) FROM usage.$table FINAL"
    a=$(chq "$CH0" "$digest")
    b=$(chq "$CH1_STS-0" "$digest")
    echo "$table：副本 0 [$a] 副本 1 [$b]"
    [ "$a" = "$b" ] && { same=true; break; }
    sleep 3
  done
  $same || { echo "$table 两副本不一致"; exit 1; }
done

step "审计日志复制到 ClickHouse：门户 PostgreSQL 的链尾行已在 ClickHouse 且哈希一致"
pg_tail=$(kubectl -n "$NS" exec "$primary" -c postgres -- psql -At -F ' ' -d portal -c \
  "SELECT id, hash FROM audit_log ORDER BY id DESC LIMIT 1")
[ -n "$pg_tail" ] || { echo "门户没有审计记录"; exit 1; }
ch_hash=""
for i in $(seq 1 40); do  # worker 每 60 秒复制一次；之后新增的行不影响这一行的比对
  ch_hash=$(chq "$CH0" "SELECT hash FROM usage.audit_log FINAL WHERE id = ${pg_tail%% *}")
  [ "$ch_hash" = "${pg_tail#* }" ] && break
  sleep 3
done
echo "PG 链尾 [$pg_tail]，ClickHouse 同 id 的哈希 [$ch_hash]"
[ "$ch_hash" = "${pg_tail#* }" ] || { echo "审计日志未复制到 ClickHouse"; exit 1; }

step "生产灰度动作（tools/cd/release.sh）：灰度 LiteLLM 副本进入 Service 后端、核对通过、关闭后只剩稳定版"
export RELEASE NAMESPACE="$NS" CHART TIMEOUT=10m
"$REPO/tools/cd/release.sh" canary e2e
"$REPO/tools/cd/release.sh" check
"$REPO/tools/cd/release.sh" abort
# 没有匹配的 Pod 时 kubectl wait 会报错，所以轮询
for _ in $(seq 60); do
  [[ -z "$(kubectl -n "$NS" get pods -l gateway-platform/track=canary -o name)" ]] && break
  sleep 3
done
[[ -z "$(kubectl -n "$NS" get pods -l gateway-platform/track=canary -o name)" ]] || { echo "灰度 Pod 未退出"; exit 1; }
if kubectl -n "$NS" get deploy "$RELEASE-gateway-platform-litellm-canary" >/dev/null 2>&1; then
  echo "关闭灰度后灰度 Deployment 仍在"; exit 1
fi

step "通过"
