"""Check redacted run artifacts against the prior 36 and the current public API."""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/verification"
BUNDLE = DOC / "shuheng-real-36"
WEB = ROOT / "apps/portal_web"


def read(name: str) -> dict[str, Any]:
    result = json.loads((BUNDLE / (name + ".json")).read_text())
    assert isinstance(result, dict)
    return result


def rows(path: Path) -> dict[str, list[str]]:
    records = {}
    for line in path.read_text().splitlines():
        if re.match(r"^\| [A-Z]+-\d+ \|", line):
            _, code, *rest, _ = [x.strip() for x in line.split("|")]
            assert code not in records
            records[code] = rest
    return records


def matrices() -> None:
    baseline = rows(DOC / "shuheng-empty-164.md")
    actual = rows(BUNDLE.with_suffix(".md"))
    selected = {code for code, cols in baseline.items() if cols[1] in ("受控回归", "待外验")}
    assert len(baseline) == 164 and len(selected) == 36 and set(actual) == selected
    assert Counter(line[1] for line in actual.values()) == {"实测": 20, "部分": 6, "外验": 10}
    runs = read("runs")
    for code, (page, status, details, keys) in actual.items():
        assert page == baseline[code][0] and details
        assert (status == "外验") == (baseline[code][1] == "待外验")
        assert keys and set(keys.split()) <= set(runs) | {"proxy", "deny", "pw", "HA"}
    for filename in ("index", "demo"):
        evidence = read(filename)
        assert not evidence["errors"]
        data = evidence["evidence"]
        assert len(data) == 164 and {v["id"] for v in data} == set(baseline)
        for record in data:
            assert record["page"] + "?topic=" + record["id"] in baseline[record["id"]][0]
    for group in runs.values():
        assert group and all(
            (WEB / "e2e" / entry["file"]).is_file() and entry["name"] for entry in group
        )
    api = (DOC / "shuheng-real-36-api.md").read_text()
    routes = json.loads((WEB / "src/api/openapi.json").read_text())["paths"]
    methods = {"get", "post", "put", "delete", "patch", "options", "head", "trace"}
    want = {
        f"{verb.upper()} {path}"
        for path, spec in routes.items()
        for verb in spec
        if verb in methods
    }
    # The preceding 36-item report predates the standalone archive custody endpoint.
    want.remove("GET /api/v1/content-archive/custody")
    assert set(re.findall(r"^\| `([A-Z]+ /[^`]+)` \|", api, re.M)) == want
    assert f"共 {len(want)} 个操作有成功响应" in api
    assert f"共 {sum(map(len, runs.values()))} 条 Playwright 跟踪记录" in api
    buttons = (DOC / "shuheng-real-36-buttons.md").read_text()
    total, clicked = map(int, re.findall(r"共 (\d+) 个业务模板位置，实际触发 (\d+) 个", buttons)[0])
    assert (
        total
        == clicked
        == len(re.findall(r"^\| \[.+ 第 \d+ 行\].+ \| [1-9]\d* \|$", buttons, re.M))
    )
    print(len(actual), len(want), clicked)


def receipts() -> None:
    initial = read("before")
    for table in (
        "customer_org",
        "channel",
        "api_token",
        "ledger_entry",
        "ledger_txn",
        "usage_record",
    ):
        assert initial[table] == 0
    results = read("results")
    detail = read("more")
    usage = results["usage"]
    assert usage["records"] == usage["distinct_calls"] == usage["matched"] + detail["points_only"]
    assert usage["matched"] == usage["transactions"] == results["ledger"]["consumption"]
    assert results["entries"] == 2 * sum(results["ledger"].values())
    assert (
        results["closing_holds"]
        == results["net"]
        == results["personal_calls"]
        == results["pending_unmatched"]
        == detail["failed_balance"]
        == 0
    )
    (combo,) = detail["bundle"]
    assert (
        len(combo["stages"]) == 3
        and sum(x["cost_micros"] for x in combo["stages"]) == combo["cost"] == 283
    )
    assert combo["sale"] == 10000
    hits = [v for v in detail["cache_window"] if v["usage"]["output_tokens"] == 0]
    assert len(hits) == 2 and all(
        v["usage"]["cache_read_tokens"] == 14 and v["bill"] == 28 for v in hits
    )
    recovery = read("report")
    assert recovery["before"] == recovery["after"] and recovery["difference"] == 0
    assert all(recovery[k] for k in ("matched_rows", "accounts_consistent", "backup_verified"))
    drill = read("scaling")["drill"]
    assert len(set(drill["before"].values())) == 2
    assert drill["removed"] in drill["before"] and drill["removed"] not in drill["after"]
    assert set(drill["responders"][1]) == set(drill["before"]) - {drill["removed"]}
    sizes = [s["ready"] for s in drill["samples"]]
    assert sizes[0] == sizes[-1] == 2 and max(sizes) == 4
    print(usage["records"], drill["restore_ms"])


if __name__ == "__main__":
    matrices()
    receipts()
