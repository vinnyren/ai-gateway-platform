#!/usr/bin/env bash
# 派生镜像冒烟测试（CI 使用）：
#   1. 设置 LITELLM_LICENSE 时必须拒绝启动（退出码 78）
#   2. 正常启动后，经 gateway_ext 钩子完成一次模拟调用
#   3. 门户使用的 Admin API 契约测试（需在仓库根目录、有 uv）
set -euo pipefail
IMAGE="${1:?usage: smoke_test.sh <image>}"

echo "== 1. Enterprise 许可守卫"
set +e
docker run --rm -e LITELLM_LICENSE=dummy "$IMAGE" >/dev/null 2>&1
code=$?
set -e
if [ "$code" -ne 78 ]; then
  echo "期望退出码 78，实际 $code"; exit 1
fi
echo "ok"

echo "== 2. 模拟调用"
docker network create gw-smoke >/dev/null
trap 'docker rm -f gw-pg gw-litellm >/dev/null 2>&1; docker network rm gw-smoke >/dev/null 2>&1' EXIT
docker run -d --name gw-pg --network gw-smoke -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=litellm postgres:16 >/dev/null
docker run -d --name gw-litellm --network gw-smoke -p 4000:4000 \
  -e LITELLM_MASTER_KEY=sk-smoke -e DATABASE_URL=postgresql://postgres:pw@gw-pg:5432/litellm \
  "$IMAGE" >/dev/null
for _ in $(seq 1 90); do
  curl -sf localhost:4000/health/liveliness >/dev/null && break
  sleep 2
done
curl -sf localhost:4000/health/liveliness >/dev/null || { docker logs gw-litellm | tail -50; exit 1; }
body=$(curl -sf localhost:4000/v1/chat/completions \
  -H "Authorization: Bearer sk-smoke" -H "Content-Type: application/json" \
  -d '{"model":"mock-chat","messages":[{"role":"user","content":"ping"}]}')
echo "$body" | grep -q pong || { echo "$body"; docker logs gw-litellm | tail -50; exit 1; }
docker logs gw-litellm 2>&1 | grep -qi "gateway_ext" && echo "gateway_ext 已加载" || true
echo "ok"

echo "== 3. Admin API 契约"
LITELLM_CONTRACT_URL=http://localhost:4000 LITELLM_CONTRACT_KEY=sk-smoke \
  uv run pytest -q -p no:cacheprovider packages/contracts/tests/test_litellm_admin_contract.py \
  || { docker logs gw-litellm | tail -50; exit 1; }
echo "ok"
