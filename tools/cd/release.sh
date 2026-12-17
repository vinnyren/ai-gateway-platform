#!/usr/bin/env bash
# 发布动作（方案 10.3 主干 CD）：.github/workflows/cd.yml 与 kind 端到端（deploy/k8s/e2e/run.sh）共用。
#
#   release.sh deploy   <tag>   所有镜像换成 <tag> 并关闭灰度（预发部署、生产全量）
#   release.sh canary   <tag>   只起灰度 LiteLLM 副本（新镜像），稳定版与门户不动
#   release.sh check            观察期后核对灰度：副本就绪、无重启；配了 Prometheus 再看系统性拒绝比例
#   release.sh abort            关闭灰度（核对失败时回退）
#
# <tag> 是镜像标签，三个镜像共用；TAG_LITELLM、TAG_PORTAL、TAG_PORTAL_WEB 可逐个覆盖，
# CD 用它们按摘要锁定（sha-abc1234@sha256:…）。
# 环境变量：
#   RELEASE、NAMESPACE      helm 发布名与命名空间（必填）
#   CHART                   chart 路径，默认 deploy/helm/gateway-platform
#   REGISTRY                镜像仓库前缀（如 ghcr.io/acme）；为空则不改仓库，只改标签
#   VALUES                  空格分隔的 values 文件（deploy 时使用，首次安装必填）
#   CANARY_REPLICAS         灰度副本数，默认 1
#   TIMEOUT                 helm 等待时间，默认 15m
#   PROMETHEUS_URL          可选；check 时据此查灰度副本的系统性拒绝比例
#   CANARY_MAX_ERROR_RATIO  默认 0.02
#   CANARY_WINDOW           PromQL 区间，默认 10m
set -euo pipefail

CHART=${CHART:-deploy/helm/gateway-platform}
TIMEOUT=${TIMEOUT:-15m}
: "${RELEASE:?RELEASE 必填}" "${NAMESPACE:?NAMESPACE 必填}"

fullname() {
  # 与 chart 的 gw.fullname 一致：发布名已含 chart 名时不再拼接
  case "$RELEASE" in
    *gateway-platform*) echo "$RELEASE" ;;
    *) echo "$RELEASE-gateway-platform" ;;
  esac
}

# 往全局数组 ARGS 追加 helm 参数
ARGS=()
add_image_args() {
  local tag=$1
  ARGS+=(--set-string "images.litellm.tag=${TAG_LITELLM:-$tag}")
  ARGS+=(--set-string "images.portal.tag=${TAG_PORTAL:-$tag}")
  ARGS+=(--set-string "images.portalWeb.tag=${TAG_PORTAL_WEB:-$tag}")
  if [[ -n "${REGISTRY:-}" ]]; then
    ARGS+=(--set-string "images.litellm.repository=$REGISTRY/gateway-litellm")
    ARGS+=(--set-string "images.portal.repository=$REGISTRY/gateway-portal")
    ARGS+=(--set-string "images.portalWeb.repository=$REGISTRY/gateway-portal-web")
  fi
}

add_values_args() {
  local file
  for file in ${VALUES:-}; do ARGS+=(-f "$file"); done
}

installed() {
  helm status "$RELEASE" -n "$NAMESPACE" >/dev/null 2>&1
}

deploy() {
  local tag=${1:?用法：release.sh deploy <tag>}
  # 已安装时沿用线上 values 再叠加本次文件（--reset-then-reuse-values：chart 新增的默认值也生效）
  if installed; then ARGS+=(--reset-then-reuse-values); fi
  add_values_args
  add_image_args "$tag"
  helm upgrade --install "$RELEASE" "$CHART" -n "$NAMESPACE" --create-namespace \
    "${ARGS[@]}" --set litellm.canary.enabled=false \
    --wait --timeout "$TIMEOUT"
}

canary() {
  local tag=${1:?用法：release.sh canary <tag>}
  installed || { echo "还没有安装 $RELEASE，首次发布直接 deploy"; exit 1; }
  if [[ -n "${REGISTRY:-}" ]]; then
    # 灰度沿用稳定版的镜像仓库、只换标签，所以两者必须一致
    local current
    current=$(helm get values "$RELEASE" -n "$NAMESPACE" --all -o json \
      | python3 -c 'import json,sys; print(json.load(sys.stdin)["images"]["litellm"]["repository"])')
    if [[ "$current" != "$REGISTRY/gateway-litellm" ]]; then
      echo "线上 LiteLLM 镜像仓库是 $current，与 $REGISTRY/gateway-litellm 不同，不能灰度；先 deploy 一次"
      exit 1
    fi
  fi
  helm upgrade "$RELEASE" "$CHART" -n "$NAMESPACE" --reset-then-reuse-values \
    --set litellm.canary.enabled=true \
    --set-string "litellm.canary.tag=${TAG_LITELLM:-$tag}" \
    --set "litellm.canary.replicas=${CANARY_REPLICAS:-1}" \
    --wait --timeout "$TIMEOUT"
  kubectl -n "$NAMESPACE" rollout status "deploy/$(fullname)-litellm-canary" --timeout "$TIMEOUT"
}

check() {
  local name selector
  name="$(fullname)-litellm-canary"
  selector="app.kubernetes.io/instance=$RELEASE,app.kubernetes.io/component=litellm,gateway-platform/track=canary"
  kubectl -n "$NAMESPACE" rollout status "deploy/$name" --timeout 2m
  local restarts
  restarts=$(kubectl -n "$NAMESPACE" get pods -l "$selector" \
    -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.restartCount}{"\n"}{end}{end}' \
    | awk '{s += $1} END {print s + 0}')
  echo "灰度副本重启次数：$restarts"
  [[ "$restarts" == 0 ]] || { echo "灰度副本有重启"; return 1; }
  # 灰度副本必须已进入 Service 的后端，否则观察期没有流量
  local ready
  ready=$(kubectl -n "$NAMESPACE" get endpointslices -l "kubernetes.io/service-name=$(fullname)-litellm" \
    -o jsonpath='{range .items[*]}{range .endpoints[*]}{.targetRef.name}{" "}{.conditions.ready}{"\n"}{end}{end}' \
    | grep -c "^$name-.* true$" || true)
  echo "Service 后端中就绪的灰度副本：$ready"
  [[ "$ready" -ge 1 ]] || { echo "灰度副本不在 Service 后端里"; return 1; }
  if [[ -n "${PROMETHEUS_URL:-}" ]]; then
    local window=${CANARY_WINDOW:-10m} max=${CANARY_MAX_ERROR_RATIO:-0.02} pods="$name-.*"
    # 系统性拒绝（计费不可用）占全部预扣的比例；余额不足等业务拒绝不算
    local query="sum(rate(gw_reserve_total{result=\"billing_unavailable\",pod=~\"$pods\"}[$window])) / clamp_min(sum(rate(gw_reserve_total{pod=~\"$pods\"}[$window])), 1e-9)"
    local ratio
    ratio=$(curl -fsS --get "$PROMETHEUS_URL/api/v1/query" --data-urlencode "query=$query" \
      | python3 -c 'import json,sys; r=json.load(sys.stdin)["data"]["result"]; print(r[0]["value"][1] if r else "0")')
    echo "灰度副本系统性拒绝比例：$ratio（上限 $max）"
    python3 -c "import sys; sys.exit(0 if float('$ratio') <= float('$max') else 1)" \
      || { echo "灰度副本系统性拒绝比例超限"; return 1; }
  fi
}

abort() {
  helm upgrade "$RELEASE" "$CHART" -n "$NAMESPACE" --reset-then-reuse-values \
    --set litellm.canary.enabled=false --wait --timeout "$TIMEOUT"
}

cmd=${1:-}
shift || true
case "$cmd" in
  deploy) deploy "$@" ;;
  canary) canary "$@" ;;
  check) check ;;
  abort) abort ;;
  *) sed -n '2,20p' "$0"; exit 2 ;;
esac
