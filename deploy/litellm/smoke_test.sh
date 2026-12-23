#!/usr/bin/env bash
# 派生镜像冒烟测试（CI 使用）：
#   1. 设置 LITELLM_LICENSE 时必须拒绝启动（退出码 78）
#   2. 正常启动后，经 gateway_ext 钩子完成一次模拟调用
#   3. 门户使用的 Admin API 契约测试（需在仓库根目录、有 uv）
#   4. 门户令牌的调用产生结算事件（Valkey Stream）；发往 Langfuse 的数据不含调用内容
#   5. 调用内容入队待留存；关闭留存的部门（team metadata.retain_content=false）不入队
#   6. 部门硬预算：team 花费超过 max_budget 后返回 429（budget_exceeded）
#   7. 门户配额停用：/team/block 后该 team 的令牌被拒，再投影（/team/update）不会解封，/team/unblock 恢复
#   8. 内部实验模型隔离（ADR-0018）：access group 与插件硬过滤各自挡住客户组织
#   9. 网关指标端口（GW_METRICS_PORT）暴露 gw_* 指标，且不在业务端口上
#  10. 令牌来源 IP 白名单（方案 5.17）：metadata.allowed_cidrs 之外的来源被插件拒绝，伪造的
#      X-Forwarded-For 不算数；/key/update 按哈希整体替换 metadata 后立即生效
#  11. 令牌有效期：门户以 duration="<秒>s" 签发，到期后 LiteLLM 鉴权 401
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
trap 'docker rm -f gw-pg gw-litellm gw-valkey gw-otlp >/dev/null 2>&1; docker network rm gw-smoke >/dev/null 2>&1' EXIT
docker run -d --name gw-pg --network gw-smoke -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=litellm postgres:16 >/dev/null
docker run -d --name gw-valkey --network gw-smoke valkey/valkey:8 >/dev/null
docker run -d --name gw-otlp --network gw-smoke \
  -v "$(cd "$(dirname "$0")" && pwd)/fake_otlp_collector.py:/collector.py:ro" \
  python:3.12-slim python /collector.py 4318 /tmp/otlp.bin >/dev/null
docker run -d --name gw-litellm --network gw-smoke -p 4000:4000 -p 9100:9100 -e GW_METRICS_PORT=9100 \
  -e LITELLM_MASTER_KEY=sk-smoke -e DATABASE_URL=postgresql://postgres:pw@gw-pg:5432/litellm \
  -e GATEWAY_VALKEY_URL=redis://gw-valkey:6379/0 \
  -e LANGFUSE_OTEL_HOST=http://gw-otlp:4318 -e LANGFUSE_PUBLIC_KEY=pk-lf-smoke -e LANGFUSE_SECRET_KEY=sk-lf-smoke \
  -e OTEL_BSP_SCHEDULE_DELAY=500 \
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

echo "== 4. 结算事件与 Langfuse 元数据"
MARK="SMOKE-SECRET-$$"
key=$(curl -sf localhost:4000/key/generate -H "Authorization: Bearer sk-smoke" -H "Content-Type: application/json" \
  -d '{"metadata":{"kind":"internal","token_id":"tok-smoke","department_id":"dep-smoke","employee_id":"emp-smoke"}}' \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["key"])')
for stream in false true; do
  curl -sf localhost:4000/v1/chat/completions -H "Authorization: Bearer $key" -H "Content-Type: application/json" \
    -d "{\"model\":\"mock-chat\",\"stream\":$stream,\"messages\":[{\"role\":\"user\",\"content\":\"$MARK\"}]}" >/dev/null
done
# 导出到 Langfuse 是批量、异步的，第 2 步主密钥的 ping 也会被导出。
# 只等「已有导出」会在本步两次调用导出之前就放行，于是检查落空（竞态）。
# 所以先等本步调用的令牌元数据出现在导出里，再等导出静止，确保两次调用都已导出，
# 最后才检查导出内容。上面把批次间隔设为 0.5 s（OTEL_BSP_SCHEDULE_DELAY），
# 3 s 内导出数不变即视为静止，留出 6 倍余量。
exports() { docker exec gw-otlp sh -c 'grep -ac "^=== " /tmp/otlp.bin 2>/dev/null' || echo 0; }
n=0
seen=no
for _ in $(seq 1 30); do
  n=$(docker exec gw-valkey valkey-cli XLEN usage_events)
  if docker exec gw-otlp grep -aq "tok-smoke" /tmp/otlp.bin 2>/dev/null; then seen=yes; fi
  [ "$n" -ge 2 ] && [ "$seen" = yes ] && break
  sleep 2
done
count=$(exports)
for _ in $(seq 1 10); do
  sleep 3
  now=$(exports)
  [ "$now" = "$count" ] && break
  count=$now
done
echo "usage_events=$n otlp_exports=$count token_metadata=$seen"
[ "$n" -ge 2 ] || { docker logs gw-litellm 2>&1 | tail -50; echo "结算事件未写入"; exit 1; }
docker exec gw-valkey valkey-cli XRANGE usage_events - + COUNT 1 | grep -q '"principal_id":"dep-smoke"' \
  || { echo "结算事件内容不符"; exit 1; }
[ "$seen" = yes ] || { docker logs gw-litellm 2>&1 | tail -50; echo "Langfuse 未收到令牌元数据"; exit 1; }
if docker exec gw-otlp grep -aq "$MARK" /tmp/otlp.bin; then
  echo "发往 Langfuse 的数据包含调用内容"; exit 1
fi
echo "ok"

echo "== 5. 内容留存入队与部门开关"
docker exec gw-valkey valkey-cli XRANGE content_events - + | grep -q "$MARK" \
  || { docker logs gw-litellm 2>&1 | tail -50; echo "调用内容未入队"; exit 1; }
curl -sf localhost:4000/team/new -H "Authorization: Bearer sk-smoke" -H "Content-Type: application/json" \
  -d '{"team_id":"dept-smoke-off","team_alias":"smoke-off","metadata":{"retain_content":false}}' >/dev/null
off_key=$(curl -sf localhost:4000/key/generate -H "Authorization: Bearer sk-smoke" -H "Content-Type: application/json" \
  -d '{"team_id":"dept-smoke-off","metadata":{"kind":"internal","token_id":"tok-off","department_id":"dep-off"}}' \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["key"])')
OFF_MARK="SMOKE-OFF-$$"
before=$(docker exec gw-valkey valkey-cli XLEN usage_events)
curl -sf localhost:4000/v1/chat/completions -H "Authorization: Bearer $off_key" -H "Content-Type: application/json" \
  -d "{\"model\":\"mock-chat\",\"messages\":[{\"role\":\"user\",\"content\":\"$OFF_MARK\"}]}" >/dev/null
for _ in $(seq 1 30); do
  [ "$(docker exec gw-valkey valkey-cli XLEN usage_events)" -gt "$before" ] && break
  sleep 1
done
[ "$(docker exec gw-valkey valkey-cli XLEN usage_events)" -gt "$before" ] || { echo "关闭留存的部门未产生结算事件"; exit 1; }
sleep 2  # 同一回调里内容在结算事件之后发布，留出时间，避免「还没发布」被误判为「没有入队」
if docker exec gw-valkey valkey-cli XRANGE content_events - + | grep -q "$OFF_MARK"; then
  echo "关闭留存的部门内容仍被入队"; exit 1
fi
echo "ok"

echo "== 6. 部门硬预算超限返回 429"
# mock-chat 没有单价，花费恒为 0；另建一个带单价的模拟模型（经 /model/new 建的模型，单价须写在
# litellm_params 里，写在 model_info 里不计费），两次调用即可超过预算
curl -sf localhost:4000/model/new -H "Authorization: Bearer sk-smoke" -H "Content-Type: application/json" \
  -d '{"model_name":"priced-mock","litellm_params":{"model":"openai/priced-mock","api_key":"not-used","mock_response":"pong",
       "input_cost_per_token":0.001,"output_cost_per_token":0.001}}' >/dev/null
curl -sf localhost:4000/team/new -H "Authorization: Bearer sk-smoke" -H "Content-Type: application/json" \
  -d '{"team_id":"dept-smoke-budget","max_budget":0.01,"budget_duration":"1d"}' >/dev/null
budget_key=$(curl -sf localhost:4000/key/generate -H "Authorization: Bearer sk-smoke" -H "Content-Type: application/json" \
  -d '{"team_id":"dept-smoke-budget","metadata":{"kind":"internal","token_id":"tok-budget","department_id":"dep-budget"}}' \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["key"])')
codes=""
for _ in $(seq 1 10); do
  code=$(curl -s -o /tmp/budget.json -w "%{http_code}" localhost:4000/v1/chat/completions \
    -H "Authorization: Bearer $budget_key" -H "Content-Type: application/json" \
    -d '{"model":"priced-mock","messages":[{"role":"user","content":"hello budget"}]}')
  codes="$codes $code"
  [ "$code" != 200 ] && break
  sleep 1
done
echo "状态码：$codes"
[ "$code" = 429 ] && grep -q budget_exceeded /tmp/budget.json \
  || { cat /tmp/budget.json; echo; echo "超预算未返回 429 budget_exceeded"; exit 1; }
echo "ok"

echo "== 7. 部门配额停用与恢复（门户 budget-guard 使用的 /team/block）"
admin=(-H "Authorization: Bearer sk-smoke" -H "Content-Type: application/json")
curl -sf localhost:4000/team/new "${admin[@]}" -d '{"team_id":"dept-smoke-block"}' >/dev/null
block_key=$(curl -sf localhost:4000/key/generate "${admin[@]}" -d '{"team_id":"dept-smoke-block"}' \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["key"])')
call_blocked_team() {
  curl -s -o /tmp/block.json -w "%{http_code}" localhost:4000/v1/chat/completions \
    -H "Authorization: Bearer $block_key" -H "Content-Type: application/json" \
    -d '{"model":"mock-chat","messages":[{"role":"user","content":"hello block"}]}'
}
[ "$(call_blocked_team)" = 200 ] || { cat /tmp/block.json; echo "封禁前调用失败"; exit 1; }
curl -sf localhost:4000/team/block "${admin[@]}" -d '{"team_id":"dept-smoke-block"}' >/dev/null
# 门户投影用 /team/update 全量覆盖 team，不能把封禁冲掉
curl -sf localhost:4000/team/update "${admin[@]}" \
  -d '{"team_id":"dept-smoke-block","team_alias":"smoke","metadata":{},"max_budget":null,"budget_duration":null}' >/dev/null
code=$(call_blocked_team)
# 停用部门仍须拒绝访问。对外契约隐藏代理内部的部门标识和异常原文。
[ "$code" = 401 ] && grep -q '"code":"authentication_error"' /tmp/block.json && ! grep -q 'dept-smoke-block' /tmp/block.json \
  || { cat /tmp/block.json; echo; echo "封禁后调用未被拒绝（$code）"; exit 1; }
curl -sf localhost:4000/team/unblock "${admin[@]}" -d '{"team_id":"dept-smoke-block"}' >/dev/null
[ "$(call_blocked_team)" = 200 ] || { cat /tmp/block.json; echo "解封后调用失败"; exit 1; }
echo "ok"

echo "== 8. 内部实验模型隔离"
"$(dirname "$0")/experiment_isolation_check.sh" http://localhost:4000 sk-smoke \
  || { docker logs gw-litellm | tail -50; exit 1; }
echo "ok"

echo "== 9. 网关指标"
metrics=$(curl -sf localhost:9100/metrics) || { docker logs gw-litellm | tail -50; echo "指标端口无响应"; exit 1; }
for name in gw_reserve_total gw_billing_circuit_open gw_price_snapshot_version gw_moderation_checks_total gw_moderation_seconds; do
  echo "$metrics" | grep -q "^# TYPE $name " || { echo "缺少指标 $name"; exit 1; }
done
echo "ok"

echo "== 10. 令牌来源 IP 白名单"
# 容器未设 GATEWAY_TRUSTED_PROXY_HOPS（默认 0）：调用方 IP 即直连对端，X-Forwarded-For 一概不看
cidr=$(curl -sf localhost:4000/key/generate "${admin[@]}" \
  -d '{"metadata":{"kind":"internal","token_id":"tok-cidr","department_id":"dep-cidr","allowed_cidrs":["192.0.2.0/24"]}}')
cidr_key=$(echo "$cidr" | python3 -c 'import sys, json; print(json.load(sys.stdin)["key"])')
cidr_hash=$(echo "$cidr" | python3 -c 'import sys, json; print(json.load(sys.stdin)["token_id"])')
call_cidr() {
  curl -s -o /tmp/cidr.json -w "%{http_code}" localhost:4000/v1/chat/completions \
    -H "Authorization: Bearer $cidr_key" -H "Content-Type: application/json" -H "X-Forwarded-For: 192.0.2.10" \
    -d '{"model":"mock-chat","messages":[{"role":"user","content":"hello cidr"}]}'
}
code=$(call_cidr)
[ "$code" = 403 ] && grep -q ip_not_allowed /tmp/cidr.json \
  || { cat /tmp/cidr.json; echo; echo "白名单外的来源未被拒绝（$code）"; exit 1; }
# 门户改白名单：/key/update 传哈希、整份 metadata
curl -sf localhost:4000/key/update "${admin[@]}" -d "{\"key\":\"$cidr_hash\",\"metadata\":{\"kind\":\"internal\",\"token_id\":\"tok-cidr\",\"department_id\":\"dep-cidr\",\"allowed_cidrs\":[\"0.0.0.0/0\",\"::/0\"]}}" >/dev/null
code=$(call_cidr)
[ "$code" = 200 ] || { cat /tmp/cidr.json; echo; echo "放开白名单后调用失败（$code）"; docker logs gw-litellm | tail -30; exit 1; }
echo "ok"

echo "== 11. 令牌有效期"
exp_key=$(curl -sf localhost:4000/key/generate "${admin[@]}" \
  -d '{"duration":"3s","metadata":{"kind":"internal","token_id":"tok-exp","department_id":"dep-exp"}}' \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["key"])')
call_exp() {
  curl -s -o /tmp/exp.json -w "%{http_code}" localhost:4000/v1/chat/completions \
    -H "Authorization: Bearer $exp_key" -H "Content-Type: application/json" \
    -d '{"model":"mock-chat","messages":[{"role":"user","content":"hello expiry"}]}'
}
code=$(call_exp)
[ "$code" = 200 ] || { cat /tmp/exp.json; echo; echo "有效期内调用失败（$code）"; exit 1; }
sleep 5
code=$(call_exp)
[ "$code" = 401 ] || { cat /tmp/exp.json; echo; echo "到期的令牌未被拒绝（$code）"; exit 1; }
echo "ok"
