#!/usr/bin/env bash
# kind 端到端：装 Operator → 构建并加载镜像 → 部署平台 chart → helm test → PG 备份到对象存储。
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
  kubectl -n "$NS" get events --sort-by=.lastTimestamp | tail -60 || true
  kubectl -n "$NS" get cluster,database,objectstore,backup,clickhouseinstallation,keycloak,keycloakrealmimport -o wide || true
  for pod in $(kubectl -n "$NS" get pods -o name 2>/dev/null); do
    echo "---- $pod"
    kubectl -n "$NS" logs "$pod" --all-containers --tail=40 || true
  done
  kubectl -n cnpg-system logs deploy/barman-cloud --tail=40 || true
}

cleanup() {
  status=$?
  [ $status -ne 0 ] && diagnose
  if [ "${KEEP_CLUSTER:-0}" != "1" ]; then kind delete cluster --name "$CLUSTER" || true; fi
  exit $status
}

step "kind 集群 $CLUSTER"
kind create cluster --name "$CLUSTER" --wait 120s
trap cleanup EXIT

if [ "${SKIP_BUILD:-0}" != "1" ]; then
  step "构建镜像"
  (cd "$REPO" && uv build --all-packages -o dist/ -q)
  docker build -q -f "$REPO/deploy/litellm/Dockerfile" -t gateway-litellm:e2e "$REPO"
  docker build -q -f "$REPO/deploy/portal/Dockerfile" -t gateway-portal:e2e "$REPO"
fi
kind load docker-image --name "$CLUSTER" gateway-litellm:e2e gateway-portal:e2e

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
for name in gateway-content-s3 gateway-pg-backup-s3; do
  secret "$name" --from-literal=access-key=e2e-access --from-literal=secret-key=e2e-secret-key
done
kubectl -n "$NS" wait --for=condition=complete job/seaweedfs-buckets --timeout=300s

step "部署平台 chart"
helm install "$RELEASE" "$CHART" -n "$NS" -f "$HERE/values-e2e.yaml" --wait --timeout 20m
kubectl -n "$NS" wait --for=condition=Ready "cluster/$RELEASE-gateway-platform-pg" --timeout=600s
kubectl -n "$NS" wait --for=condition=complete job -l app.kubernetes.io/component=migrate-clickhouse --timeout=300s
kubectl -n "$NS" wait --for=condition=Ready "keycloak/$RELEASE-gateway-platform-kc" --timeout=600s
kubectl -n "$NS" wait --for=condition=Done "keycloakrealmimport/$RELEASE-gateway-platform-kc-staff" --timeout=600s

step "helm test"
helm test "$RELEASE" -n "$NS" --logs --timeout 5m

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

step "通过"
