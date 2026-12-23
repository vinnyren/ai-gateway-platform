#!/usr/bin/env bash
# 运行条件和限制见 docs/verification/iam21.md。只操作新建的临时数据目录与本脚本的子进程。
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
: "${KEYCLOAK_ZIP:?指定干净的 Keycloak 26.8.2 ZIP 绝对路径}"
: "${LDAP_SDK_JAR:?指定 UnboundID LDAP SDK 7.0.3 JAR 绝对路径}"
for cmd in java openssl node npm helm unzip; do
  command -v "$cmd" > /dev/null
done
export PATH="$PWD/.venv/bin:$PATH"
export PYTHONPATH="$PWD/apps/portal_api/src:$PWD/apps/portal_worker/src:$PWD/packages/domain/src:$PWD/packages/contracts/src:$PWD/packages/sms/src:$PWD/packages/gateway_ext/src:$PWD/apps/portal_api/tests:$PWD/tools/e2e"
export LITELLM_LOCAL_MODEL_COST_MAP=True
python - <<'PY'
import os
import socket
from urllib.parse import urlparse
if "IAM_TEST_ADMIN_URL" in os.environ and urlparse(os.environ["IAM_TEST_ADMIN_URL"]).hostname != "127.0.0.1":
    raise SystemExit("IAM_TEST_ADMIN_URL 必须使用隔离的回环数据库")
for port in (38132,38135,38139,38141,38143,38144,38153,38154):
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1",port))
PY

IAM_LAB=$(mktemp -d "${TMPDIR:-/tmp}/sh21iam.XXXXXXXX")
export IAM_LAB
portal=""
pids=()
cleanup() {
  if [ -n "${portal:-}" ]; then kill -TERM "$portal" 2>/dev/null || true; wait "$portal" || true; fi
  for pid in "${pids[@]:-}"; do kill -TERM "$pid" 2>/dev/null || true; done
  wait || true
  rm -rf -- "$IAM_LAB"
}
trap cleanup EXIT
trap 'exit 130' INT TERM
[ -n "${IAM_DIST:-}" ] || (cd apps/portal_web && node_modules/.bin/vite build > "$IAM_LAB/web.log")
helm template sh21iam deploy/helm/gateway-platform -f deploy/helm/gateway-platform/ci/external-values.yaml \
  --set keycloak.enabled=true,keycloak.hostname=https://127.0.0.1:38143,portal.oidc.requireStaffMfa=true \
  --set portal.oidc.backchannelLogoutUrl=http://127.0.0.1:38132/api/v1/oidc/backchannel-logout \
  --show-only templates/keycloak.yaml > "$IAM_LAB/realm.yaml"
cp tools/e2e/iam/scim.mjs "$IAM_LAB"
(
  cd "$IAM_LAB"
  printf '%s\n' '{"type":"module"}' > package.json
  npm install --ignore-scripts --no-audit --no-fund scimgateway@6.3.2
  mkdir -p lib config/certs
  cp node_modules/scimgateway/lib/plugin-loki.ts lib/
  openssl req -x509 -newkey rsa:2048 -nodes -keyout k.key -out k.crt -days 1 -subj /CN=localhost \
    -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' 2>/dev/null
  cp k.key k.crt config/certs
  for key in bind password ldap-user; do openssl rand -hex 24 > "$key"; done
  unzip -q "$KEYCLOAK_ZIP"
  cp -R keycloak-26.8.2 backup
)
(cd "$IAM_LAB"; export SEED="$(openssl rand -hex 24)"; exec node --import tsx scim.mjs) > "$IAM_LAB/scim.log" 2>&1 &
pids+=("$!")
LDAP_PASSWORD="$(cat "$IAM_LAB/bind")" LDAP_USER_PASSWORD="$(cat "$IAM_LAB/ldap-user")" \
  java -cp "$LDAP_SDK_JAR" tools/e2e/iam/Directory.java > "$IAM_LAB/ldap.log" 2>&1 &
pids+=("$!")
if [ -z "${IAM_TEST_ADMIN_URL:-}" ]; then
initdb -D "$IAM_LAB/db" -U postgres -A trust --locale=C -E UTF8 > /dev/null
postgres -D "$IAM_LAB/db" -h 127.0.0.1 -p 38141 -k "$IAM_LAB" > "$IAM_LAB/pg.log" 2>&1 &
pids+=("$!")
fi
start_keycloak() {
  KC_BOOTSTRAP_ADMIN_USERNAME=lab KC_BOOTSTRAP_ADMIN_PASSWORD="$(cat "$IAM_LAB/password")" \
    JAVA_OPTS_APPEND="-Xms64m -Xmx512m -XX:ActiveProcessorCount=3" \
    "$IAM_LAB/$1/bin/kc.sh" start-dev --http-host=127.0.0.1 --https-port="$2" --http-port="$(( $2 + 10 ))" \
    --https-certificate-file="$IAM_LAB/k.crt" --https-certificate-key-file="$IAM_LAB/k.key" \
    --hostname="https://127.0.0.1:$2" > "$IAM_LAB/$1.log" 2>&1 &
  pids+=("$!")
}
start_keycloak keycloak-26.8.2 38143
start_keycloak backup 38144
SSL_CERT_FILE="$IAM_LAB/k.crt" python tools/e2e/iam/lab.py &
portal=$!
until curl -fsS http://127.0.0.1:38132/healthz >/dev/null 2>&1; do
  kill -0 "$portal" || exit 1
  sleep 1
done
NODE_EXTRA_CA_CERTS="$IAM_LAB/k.crt" node apps/portal_web/e2e/iam21.mjs
