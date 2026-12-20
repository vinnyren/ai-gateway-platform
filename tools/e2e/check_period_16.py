"""Verify published acceptance receipts. Does not contact or mutate a deployment."""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs/verification"
BUNDLE = DOC / "shuheng-period-16"


def read(name: str) -> Any:
    return json.loads((BUNDLE / f"{name}.json").read_text())


def check_coverage() -> None:
    pending = set(
        re.findall(
            r"^\| ([A-Z]+-\d+) \| .*? \| (?:部分|外验) \|",
            (DOC / "shuheng-real-36.md").read_text(),
            re.M,
        )
    )
    rows = re.findall(
        r"^\| ([A-Z]+-\d+) \| .*? \| (本机|隔离|外验) \|",
        BUNDLE.with_suffix(".md").read_text(),
        re.M,
    )
    assert len(pending) == len(rows) == 16 and pending == set(dict(rows))
    assert Counter(dict(rows).values()) == {"本机": 2, "隔离": 4, "外验": 10}
    live = read("demo/index")
    assert not live["errors"] and len(live["evidence"]) == 164
    topics = {
        item["id"]
        for item in live["evidence"]
        if item["modules"] and item["page"].startswith("/admin/")
    }
    assert pending <= topics and len(topics) == 164
    runs = read("runs")
    total = 0
    for cases in runs.values():
        for case in cases:
            assert case["name"] and (ROOT / "apps/portal_web/e2e" / case["file"]).is_file()
            total += 1
    assert total == 147
    matrix = (DOC / "shuheng-period-16-api.md").read_text()
    paths = json.loads((ROOT / "apps/portal_web/src/api/openapi.json").read_text())["paths"]
    expected = {
        method.upper() + " " + path
        for path, ops in paths.items()
        for method in ops
        if method in ("get", "put", "patch", "post", "delete", "head", "options", "trace")
    }
    routes = dict(re.findall(r"^\| `([A-Z]+ /[^`]+)` \| [^|]*\| ([^|]+?) \|", matrix, re.M))
    assert set(routes) == expected and all(
        int(v.split()[0]) or "实机通过" in v for v in routes.values()
    )
    assert "共 147 条 Playwright" in matrix
    clicks = (DOC / "shuheng-period-16-buttons.md").read_text()
    counts = re.findall(r"^\| \[.*?\| .*?\| (\d+) \|$", clicks, re.M)
    assert len(counts) == 624 and min(map(int, counts)) > 0
    print(len(rows), len(topics), total, len(routes), len(counts))


def check_settlement() -> None:
    data = read("settlement")
    (statement,) = data["month"]
    assert statement["total_micros"] == 15086
    assert statement["paid_micros"] == statement["amount_due_micros"] == 10000
    assert statement["status"] == "settled" and data["customer_payments"] == [10000]
    assert [r["amount_micros"] for r in data["receipts"]] == [62, -62]
    assert data["receipts"][1]["reversal"]
    ledger = data["ledger"]
    assert (
        ledger["txns"] * 2 == ledger["entries"] == 120
        and ledger["balance"] == data["unbalanced"] == 0
    )
    assert all(
        row["calls"] == row["requests"] == row["paid"] + row["points_only"] for row in data["usage"]
    )
    assert sum(row["calls"] for row in data["usage"]) == 58
    (partial,) = data["disconnect"]
    assert partial["booked"] and partial["bill_micros"] == 140
    traces = read("request-trace")
    accounted = {r["call_id"]: r for r in data["media"]}
    assert len(accounted) == 9 and all(
        r["entries"] == 2 and r["token"] == "REVOKED" for r in accounted.values()
    )
    # Two original image calls were traced but not billed. Keep the failure evidence.
    missing = {r["call_id"] for r in traces} - set(accounted)
    assert missing == {
        "910a6fe5-11d9-4e47-b77f-70164bee8c85",
        "33626758-d3f8-4c97-adbd-c688a8ba0510",
    }
    assert len(traces) == 8
    defects = {r["call_id"] for r in traces if sorted(r["stages"]) != ["attempt", "request"]}
    assert defects == {"183aba1f-fef5-41da-86cd-cbd1c2e92e7a"}
    assert any(r["model"] == "local-ranker" and r["call_id"] not in defects for r in traces)
    for row in traces:
        assert row["success"] and "attempt" in row["stages"]
        if row["call_id"] in accounted:
            usage = accounted[row["call_id"]]
            assert row["channel"] == usage["channel"] and row["model"] == usage["model"]
            if row["model"] == "local-diffusion":
                assert (usage["billed"], usage["cost"], usage["units"]) == (2, 1, "1")
    demo = {r["call_id"]: r for r in read("demo/usage")}
    verified = [
        json.loads(line) for line in (BUNDLE / "demo/traces.jsonl").read_text().splitlines()
    ]
    assert len(demo) == len(verified) == 2 and {r["call_id"] for r in verified} == set(demo)
    for row in verified:
        item = demo[row["call_id"]]
        assert item["token"] == "REVOKED" and item["entries"] == 2 and item["succeeded"]
        assert (
            row["success"]
            and row["channel"] == item["channel_id"]
            and sorted(row["stages"]) == ["attempt", "request"]
        )


def check_services() -> None:
    start, keep, finish = [read(f"shred-{stage}") for stage in ("before", "keep", "after")]
    assert start["decrypted"] == keep["removed"] + keep["held"] == 17
    assert keep["held"] == finish["removed"] == 1 and not finish["remaining"]
    assert keep["destroyed"] + finish["destroyed"] == 3 and finish["idempotent"]
    recovered = read("ledger-restore")
    assert recovered["before"] == recovered["after"] == 37 and not recovered["difference"]
    assert all(
        recovered[k]
        for k in ("backup_verified", "replayed", "matched_rows", "accounts_consistent", "writable")
    )
    assert all(recovered["gateway"][k] == 200 for k in ("primary", "secondary", "repeated"))
    drill = read("scaling-gateway")["drill"]
    assert set(drill["responders"][1]) == set(drill["before"]) - {drill["removed"]}
    assert len(set(drill["after"].values())) == 2
    sizes = [item["ready"] for item in drill["samples"]]
    assert sizes[0] == sizes[-1] == 2 and max(sizes) == 4
    assert read("load")["errors"] == 0 and read("load")["requests"] == 16066


if __name__ == "__main__":
    check_settlement()
    check_services()
    check_coverage()
