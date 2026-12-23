"""用本地命令替身验证正式 CD 脚本。"""

import json
import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("values", "accepted"),
    [
        ({}, False),
        ({"ok": 0}, False),
        ({"ok": "NaN"}, False),
        ({"ok": 25}, True),
        ({"ok": 98, "billing_unavailable": 2}, True),
        ({"ok": 97, "billing_unavailable": 3}, False),
    ],
)
def test_rollout_check(tmp_path: Path, values: dict[str, int | str], accepted: bool) -> None:
    kubectl = tmp_path / "kubectl"
    kubectl.write_text("""#!/bin/sh
case "$*" in
  *endpointslices*) echo 'gw-gateway-platform-litellm-canary-abc true' ;;
  *'get pods'*) echo 0 ;;
esac
""")
    rows = [{"metric": {"result": k}, "value": [0, str(v)]} for k, v in values.items()]
    curl = tmp_path / "curl"
    curl.write_text("""#!/bin/sh
echo "$*" > "$OUT"
echo "$DATA"
""")
    for command in (kubectl, curl):
        command.chmod(0o700)
    query = tmp_path / "query"
    result = subprocess.run(
        ["bash", "tools/cd/release.sh", "check"],
        env={
            "NAMESPACE": "review",
            "RELEASE": "gw",
            "PROMETHEUS_URL": "http://example.invalid",
            "DATA": json.dumps({"status": "success", "data": {"result": rows}}),
            "OUT": str(query),
            "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        },
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert 'namespace="review"' in query.read_text()
    assert (result.returncode == 0) == accepted, result.stderr
