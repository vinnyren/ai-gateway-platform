#!/usr/bin/env bash
# 安装平台依赖的 Operator（方案 11.2），版本固定，升级时改这里并跑 kind 端到端。
# 集群级组件，每个集群装一次；平台 chart（deploy/helm/gateway-platform）只声明它们的自定义资源。
#
#   cert-manager              Apache-2.0   Barman Cloud 插件的 TLS 证书
#   CloudNativePG             Apache-2.0   PostgreSQL
#   Barman Cloud 插件          Apache-2.0   PG 的 WAL 归档与备份（1.32 起内置实现移除，必须用插件）
#   Altinity ClickHouse       Apache-2.0   ClickHouse
#   Keycloak Operator         Apache-2.0   Keycloak（集群级，监听所有命名空间）
#
# 用法：deploy/k8s/operators/install.sh [--skip-keycloak]
set -euo pipefail

CERT_MANAGER_VERSION=v1.21.3
CNPG_VERSION=1.31.0
BARMAN_PLUGIN_VERSION=v0.16.0
CLICKHOUSE_OPERATOR_VERSION=0.28.0
KEYCLOAK_OPERATOR_VERSION=26.8.2

skip_keycloak=false
[ "${1:-}" = "--skip-keycloak" ] && skip_keycloak=true

step() { echo; echo "==> $*"; }

step "cert-manager ${CERT_MANAGER_VERSION}"
kubectl apply -f "https://github.com/cert-manager/cert-manager/releases/download/${CERT_MANAGER_VERSION}/cert-manager.yaml"
kubectl -n cert-manager rollout status deploy/cert-manager-webhook --timeout=300s

step "CloudNativePG ${CNPG_VERSION}"
kubectl apply --server-side -f "https://github.com/cloudnative-pg/cloudnative-pg/releases/download/v${CNPG_VERSION}/cnpg-${CNPG_VERSION}.yaml"
kubectl -n cnpg-system rollout status deploy/cnpg-controller-manager --timeout=300s

step "Barman Cloud 插件 ${BARMAN_PLUGIN_VERSION}（须与 CNPG 同一命名空间）"
kubectl apply -f "https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/${BARMAN_PLUGIN_VERSION}/manifest.yaml"
kubectl -n cnpg-system rollout status deploy/barman-cloud --timeout=300s

step "Altinity ClickHouse Operator ${CLICKHOUSE_OPERATOR_VERSION}"
kubectl apply -f "https://raw.githubusercontent.com/Altinity/clickhouse-operator/release-${CLICKHOUSE_OPERATOR_VERSION}/deploy/operator/clickhouse-operator-install-bundle.yaml"
kubectl -n kube-system rollout status deploy/clickhouse-operator --timeout=300s

if ! $skip_keycloak; then
  step "Keycloak Operator ${KEYCLOAK_OPERATOR_VERSION}（集群级）"
  kubectl create namespace keycloak-operator --dry-run=client -o yaml | kubectl apply -f -
  kubectl apply -k "https://github.com/keycloak/keycloak-k8s-resources//kubernetes/cluster-wide?ref=${KEYCLOAK_OPERATOR_VERSION}"
  kubectl -n keycloak-operator rollout status deploy/keycloak-operator --timeout=300s
fi

echo; echo "operators ready"
