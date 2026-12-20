"""交付证据自检。校验清单、页面、测试记录和结算摘要，不替代运行服务或业务验收。"""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "apps/portal_web"
DOC = ROOT / "docs/verification"
OUT = DOC / "shuheng-empty"


def read(name: str) -> dict[str, Any]:
    data = json.loads((OUT / f"{name}.json").read_text())
    assert isinstance(data, dict)
    return data


def check_matrix(scenarios: dict[str, Any]) -> None:
    original = (ROOT / "docs/proposals/shuheng-v1.9/matrix.md").read_text()
    spec = [
        (r[0], r[1], r[2][:2])
        for line in original.splitlines()
        if re.match(r"^\| [A-Z]+-\d\d \| .+ \| P[0-2]", line)
        if (r := [v.strip() for v in line.split("|")[1:-1]])
    ]
    routes = [
        json.loads(line.strip().removesuffix(","))
        for line in (WEB / "src/featureGuide.ts").read_text().splitlines()
        if line.strip().startswith("[")
    ]
    pages = read("pages")
    evidence = {r["id"]: r for r in pages["evidence"]}
    assert not pages["errors"]
    assert len(spec) == len(routes) == len(evidence) == len(pages["evidence"]) == 164
    assert set(spec) == {(key, title, priority) for key, title, priority, *_ in routes}
    table = (DOC / "shuheng-empty-164.md").read_text()
    seen: dict[str, str] = {}
    level = ""
    for line in table.splitlines():
        if line.startswith("## P"):
            level = line.split()[1]
        if not re.match(r"^\| [A-Z]+-\d\d \|", line):
            continue
        key, link, result, notes, anchor, proof = [v.strip() for v in line.split("|")[1:-1]]
        assert key not in seen and notes and anchor and proof, key
        assert result in {"空库实测", "沙箱验证", "受控回归", "待外验"}
        assert (key, link.partition("]")[0][1:], level) in spec
        doc = evidence[key]
        assert doc["modules"] and doc["user"] and doc["page"] + "?topic=" + key in link
        source = re.findall(r"\[([^]]+)\]", proof)[0]
        if "scenarios.json" in proof:
            assert (
                source in scenarios["suites"]
                or "z/" + source in scenarios["stages"]
                or (source == "ac" and "ac/publish" in scenarios["stages"])
            ), key
        else:
            assert any(
                row["file"] == source + ".e2e.ts"
                for run in scenarios["suites"].values()
                for row in run
            ), key
        seen[key] = result
    for key, _, _, route, _, help_text in routes:
        assert key in seen and help_text and evidence[key]["page"] == "/admin/" + route, key
    for doc_path in DOC.glob("shuheng-empty*.md"):
        for ref in re.findall(r"\]\((?!https?:)([^)#]+)", doc_path.read_text()):
            assert (doc_path.parent / ref).exists(), ref
    print(dict(Counter(seen.values())))


def check_runs(scenarios: dict[str, Any]) -> None:
    initial = read("baseline")
    assert initial["proxy_models"] == 0
    assert {k for k, v in initial["portal"].items() if v} <= {
        "alembic_version",
        "maintenance_run",
        "maintenance_history",
    }
    assert {"channel", "customer_org", "usage_record", "ledger_txn", "api_token"} <= set(
        initial["portal"]
    )
    results = read("results")
    usage = results["usage"]
    assert usage["records"] > 0
    assert usage["matched"] == usage["records"] == usage["transactions"] == usage["distinct_calls"]
    assert results["ledger"]["consumption"] == usage["transactions"]
    assert results["personal_calls"] == results["pending_unmatched"] == results["empty_holds"] == 0
    assert results["tasks"] and not any(results["tasks"].values())
    for key, group in scenarios["suites"].items():
        assert group, key
        for row in group:
            assert row["name"] and (WEB / "e2e" / row["file"]).is_file(), key
    counts: Counter[str] = Counter()
    for key, group in scenarios["suites"].items():
        counts[
            "regular" if key.startswith("pw-") else "separate" if key == "confirmed" else "fresh"
        ] += len(group)
    assert all(scenarios[k] == counts[k] > 0 for k in ("regular", "separate", "fresh"))
    buttons = (DOC / "shuheng-empty-buttons.md").read_text()
    total, clicked = map(int, re.findall(r"共 (\d+) 个业务模板位置，实际触发 (\d+) 个", buttons)[0])
    assert (
        total == clicked
        and len(re.findall(r"^\| \[.+ 第 \d+ 行\].+ \| [1-9]\d* \|$", buttons, re.M)) == total
    )
    matrix = (DOC / "shuheng-empty-api.md").read_text()
    api = json.loads((WEB / "src/api/openapi.json").read_text())
    expected = {
        f"{method.upper()} {path}"
        for path, spec in api["paths"].items()
        for method in spec
        if method in ("get", "put", "post", "patch", "delete", "head", "options", "trace")
    }
    # 该快照早于以下接口。它们的当轮点击与响应见 shuheng-real-36-api.md。
    subsequent = {
        "GET /api/v1/content-archive/custody",
        "GET /api/v1/customer-orgs/{org_id}/statements/current/export",
        "PUT /api/v1/model-releases/bindings/{channel_id}/contract",
        "POST /api/v1/governance/months/{month}/fee-preview",
    }
    assert subsequent <= expected
    expected -= subsequent
    assert set(re.findall(r"^\| `([A-Z]+ /[^`]+)` \|", matrix, re.M)) == expected
    assert f"共 {len(expected)} 个操作有成功响应" in matrix
    assert f"共 {sum(counts.values())} 条 Playwright 跟踪记录" in matrix
    print(dict(counts), clicked, len(expected), usage["matched"])


if __name__ == "__main__":
    runs = read("scenarios")
    check_matrix(runs)
    check_runs(runs)
