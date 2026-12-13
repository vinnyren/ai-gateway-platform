#!/usr/bin/env bash
# 集群内压测（方案 11.1）：对一个**专用于压测**的平台 release 部署假上游并运行压测套件。
#
#   deploy/k8s/loadtest/run.sh -n gateway-loadtest -r lt [-s scenarios.json] [-o results.jsonl]
#
# 不要对生产 release 运行：插件产生的结算事件与调用内容会被 worker 写入 ClickHouse 与对象存储，
# 污染成本报表与内容留存。先用 deploy/k8s/loadtest/values-loadtest.yaml 叠加装一套独立 release，
# 跑完整个 namespace 删除。
#
# 压测 Job 与假上游复用该 release 的 LiteLLM 镜像（自带 aiohttp、redis、gw_contracts），脚本经
# ConfigMap 挂载，集群不需要额外镜像。master key 与 Valkey 连接直接引用 LiteLLM Deployment 的环境变量。
#
# 可调环境变量：
#   LOADGEN_CPU（默认 4）       压测 Job 的 CPU request，应 ≥ 场景里的 --procs
#   UPSTREAM_REPLICAS（默认 2）  假上游副本数；UPSTREAM_CPU（默认 2）每副本 CPU request
#   UPSTREAM_LATENCY_MS / UPSTREAM_TTFT_MS / UPSTREAM_CHUNKS / UPSTREAM_CHUNK_INTERVAL_MS  假上游时序
#   SUITE_ARGS                  追加给 tools/loadtest/suite.py 的参数，如 "--keys 500 --ratelimit-rpm 0"
#   JOB_TIMEOUT（默认 3600s）    等待压测 Job 完成的上限
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
NS=gateway-loadtest
RELEASE=lt
SCENARIOS="$ROOT/deploy/k8s/loadtest/scenarios.json"
OUT=loadtest-results.jsonl
KEEP=false
while getopts "n:r:s:o:k" opt; do
  case $opt in
    n) NS=$OPTARG ;;
    r) RELEASE=$OPTARG ;;
    s) SCENARIOS=$OPTARG ;;
    o) OUT=$OPTARG ;;
    k) KEEP=true ;;
    *) echo "用法：$0 -n <namespace> -r <release> [-s 场景表] [-o 结果文件] [-k 保留资源]" >&2; exit 2 ;;
  esac
done

# 按标签找 LiteLLM Deployment（名称受 fullnameOverride 等影响，不自己拼）
DEPLOY_JSON=$(kubectl -n "$NS" get deploy -o json \
  -l "app.kubernetes.io/instance=${RELEASE},app.kubernetes.io/component=litellm")

cleanup() {
  if [ "$KEEP" != true ]; then
    kubectl -n "$NS" delete job/loadtest deploy/loadtest-upstream svc/loadtest-upstream \
      configmap/loadtest-scripts --ignore-not-found --wait=false >/dev/null
  fi
}
trap cleanup EXIT

echo "==> 脚本与场景表 → ConfigMap"
kubectl -n "$NS" create configmap loadtest-scripts --dry-run=client -o yaml \
  --from-file="$ROOT/tools/loadtest/loadgen.py" \
  --from-file="$ROOT/tools/loadtest/fake_upstream.py" \
  --from-file="$ROOT/tools/loadtest/setup_litellm.py" \
  --from-file="$ROOT/tools/loadtest/ratelimit_check.py" \
  --from-file="$ROOT/tools/loadtest/suite.py" \
  --from-file=scenarios.json="$SCENARIOS" | kubectl -n "$NS" apply -f - >/dev/null

echo "==> 假上游与压测 Job"
kubectl -n "$NS" delete job/loadtest --ignore-not-found --wait=true >/dev/null
python3 "$ROOT/deploy/k8s/loadtest/manifests.py" <<<"$DEPLOY_JSON" | kubectl -n "$NS" apply -f -
kubectl -n "$NS" rollout status deploy/loadtest-upstream --timeout=5m

echo "==> 等待压测完成（日志实时输出）"
kubectl -n "$NS" wait --for=condition=Ready pod -l job-name=loadtest --timeout=5m >/dev/null || true
kubectl -n "$NS" logs -f job/loadtest || true
deadline=$((SECONDS + ${JOB_TIMEOUT:-3600}))
while :; do
  succeeded=$(kubectl -n "$NS" get job loadtest -o jsonpath='{.status.succeeded}')
  failed=$(kubectl -n "$NS" get job loadtest -o jsonpath='{.status.failed}')
  [ "${succeeded:-0}" -ge 1 ] && status=0 && break
  [ "${failed:-0}" -ge 1 ] && status=1 && break
  [ $SECONDS -ge $deadline ] && { echo "压测 Job 超时" >&2; status=1; break; }
  sleep 5
done

kubectl -n "$NS" logs job/loadtest | grep '^{"kind"' > "$OUT" || true
python3 "$ROOT/tools/loadtest/report.py" "$OUT"
echo "结果：$OUT"
exit $status
