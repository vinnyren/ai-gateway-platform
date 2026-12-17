#!/usr/bin/env bash
# 依赖漏洞扫描（方案 11.1 安全：pip-audit、osv-scanner），CI 与本地共用。
#   - pip-audit：Python 运行时依赖（uv export --no-dev，与镜像里装的一致）
#   - osv-scanner：uv.lock 与 pnpm-lock.yaml 全部依赖（含开发、构建依赖：它们在 CI 里执行）
# 豁免清单 tools/vuln/osv-scanner.toml，未到期的条目同时传给 pip-audit。
# 用法：tools/vuln/scan.sh <osv-scanner 可执行文件>
set -euo pipefail
OSV="${1:?usage: scan.sh <osv-scanner>}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CONFIG="$ROOT/tools/vuln/osv-scanner.toml"
cd "$ROOT"

ignores=$(python3 - "$CONFIG" <<'PY'
import sys, tomllib
from datetime import UTC, datetime
config = tomllib.load(open(sys.argv[1], "rb"))
now = datetime.now(UTC)
for item in config.get("IgnoredVulns", []):
    until = item.get("ignoreUntil")
    if not item.get("reason"):
        sys.exit(f"豁免 {item['id']} 缺少 reason")
    if until is None:
        sys.exit(f"豁免 {item['id']} 缺少 ignoreUntil")
    if until > now:
        print(f"--ignore-vuln {item['id']}")
PY
)

echo "== pip-audit（Python 运行时依赖）"
req="$(mktemp)"
trap 'rm -f "$req"' EXIT
uv export --locked --no-dev --no-emit-workspace --format requirements-txt -o "$req" -q
# shellcheck disable=SC2086
uvx pip-audit==2.9.0 --disable-pip -r "$req" --progress-spinner off $ignores

echo "== osv-scanner（uv.lock、pnpm-lock.yaml）"
# 离线库模式：先下载 PyPI 与 npm 的 OSV 全量库再本地比对，不把依赖清单发给 api.osv.dev
"$OSV" scan --config "$CONFIG" --offline-vulnerabilities --download-offline-databases \
  -L uv.lock -L apps/portal_web/pnpm-lock.yaml
