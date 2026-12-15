#!/usr/bin/env bash
# 内部实验模型隔离（ADR-0018）在真实 LiteLLM＋gateway_ext 上的检查：
#   1. access group：只有 gw-public 的 team，key 白名单留空也调不到 internal-experiment 组里的 exp/ 模型
#   2. 插件硬过滤：即便 team 被误配了 internal-experiment，客户组织 key 仍被 pre-call 拒绝
#   3. 开通实验权限的部门 key 能调通
# 用法：experiment_isolation_check.sh <LiteLLM 地址> <master key>
set -euo pipefail
URL="${1:?usage: experiment_isolation_check.sh <url> <master key>}"
MASTER="${2:?usage: experiment_isolation_check.sh <url> <master key>}"
S="$$-$RANDOM"
admin=(-H "Authorization: Bearer $MASTER" -H "Content-Type: application/json")
key_of() { python3 -c 'import sys, json; print(json.load(sys.stdin)["key"])'; }
call() {  # call <key> <model> → 状态码，响应体写到 /tmp/exp-iso.json
  curl -s -o /tmp/exp-iso.json -w "%{http_code}" "$URL/v1/chat/completions" \
    -H "Authorization: Bearer $1" -H "Content-Type: application/json" \
    -d "{\"model\":\"$2\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}]}"
}

curl -sf "$URL/model/new" "${admin[@]}" -d "{\"model_name\":\"exp/iso-$S\",
  \"litellm_params\":{\"model\":\"openai/iso\",\"api_key\":\"not-used\",\"mock_response\":\"exp-pong\"},
  \"model_info\":{\"id\":\"iso-$S\",\"access_groups\":[\"internal-experiment\"]}}" >/dev/null
trap 'curl -s "$URL/model/delete" "${admin[@]}" -d "{\"id\":\"iso-$S\"}" >/dev/null' EXIT

# 客户组织 team 按门户投影：models=["gw-public"]
curl -sf "$URL/team/new" "${admin[@]}" -d "{\"team_id\":\"org-iso-$S\",\"models\":[\"gw-public\"],
  \"metadata\":{\"kind\":\"customer\",\"gw_customer_org_id\":\"org-iso-$S\"}}" >/dev/null
cust=$(curl -sf "$URL/key/generate" "${admin[@]}" -d "{\"team_id\":\"org-iso-$S\",\"models\":[],
  \"metadata\":{\"kind\":\"customer\",\"token_id\":\"tok-iso-$S\",\"gw_customer_org_id\":\"org-iso-$S\"}}" | key_of)
code=$(call "$cust" "exp/iso-$S")
[ "$code" = 403 ] || { cat /tmp/exp-iso.json; echo; echo "gw-public team 调到了实验模型（$code）"; exit 1; }

# 误配：客户 team 被加上 internal-experiment；插件仍须拒绝
curl -sf "$URL/team/update" "${admin[@]}" \
  -d "{\"team_id\":\"org-iso-$S\",\"models\":[\"gw-public\",\"internal-experiment\"]}" >/dev/null
code=$(call "$cust" "exp/iso-$S")
[ "$code" = 403 ] && grep -q model_not_allowed /tmp/exp-iso.json \
  || { cat /tmp/exp-iso.json; echo; echo "插件未拦下客户组织的实验模型请求（$code）"; exit 1; }

# 开通实验权限的部门
curl -sf "$URL/team/new" "${admin[@]}" -d "{\"team_id\":\"dept-iso-$S\",
  \"models\":[\"gw-public\",\"internal-experiment\"]}" >/dev/null
internal=$(curl -sf "$URL/key/generate" "${admin[@]}" -d "{\"team_id\":\"dept-iso-$S\",
  \"metadata\":{\"kind\":\"internal\",\"token_id\":\"tok-iso-d-$S\",\"department_id\":\"dep-iso-$S\"}}" | key_of)
code=$(call "$internal" "exp/iso-$S")
[ "$code" = 200 ] && grep -q exp-pong /tmp/exp-iso.json \
  || { cat /tmp/exp-iso.json; echo; echo "开通实验权限的部门调用失败（$code）"; exit 1; }
echo "实验模型隔离：gw-public 拒绝、插件拒绝客户、部门放行"
