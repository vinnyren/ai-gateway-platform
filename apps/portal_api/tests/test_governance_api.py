"""使用独立数据库与 ClickHouse 的接口回归。"""

import asyncio
import hashlib
from typing import Any

import httpx
from portal_fakes import FakeIdP

from gw_contracts.clickhouse import ClickHouse

URL = "/api/v1/governance"
MONTH = URL + "/months/2025-02"
RETENTION = URL + "/retention"


async def test_monthly_controls(
    report_client: httpx.AsyncClient, idp: FakeIdP, ch: ClickHouse
) -> None:
    client = report_client
    maker = idp.headers("maker", ["platform_admin"])
    checker = idp.headers("checker", ["platform_admin"])
    reader = idp.headers("audit", ["auditor"])
    for headers in (idp.headers("employee"), idp.customer_headers("maker")):
        assert (await client.get(MONTH, headers=headers)).status_code == 403

    dept = (await client.post("/api/v1/departments", headers=maker, json={"name": "开发"})).json()
    project = (
        await client.post(
            f"/api/v1/departments/{dept['id']}/projects",
            headers=maker,
            json={"name": "=项目"},
        )
    ).json()
    row = {
        "day": "2025-02-01",
        "principal_kind": "department",
        "principal_id": dept["id"],
        "project_id": project["id"],
        "token_id": "t",
        "channel_id": "c",
        "model": "m",
        "calls": 1,
        "cost_micros": 1_001_000,
        "cost_missing_calls": 0,
        "computed_at": "2025-03-01 10:00:00.000",
    }
    await ch.insert("usage_daily", [row, row | {"principal_kind": "customer_org"}])

    async def get_report() -> dict[str, Any]:
        result = await client.get(MONTH, headers=reader)
        assert result.status_code == 200, result.text
        return dict(result.json())

    showback = await get_report()
    assert showback["stage"] == "showback" and showback["total_yuan"] == "1.001000"
    data = {
        "amount_yuan": "1.00",
        "reference": "INV-1",
        "note": "对账",
        "revision": showback["revision"],
    }
    invoice = MONTH + "/invoice"
    assert (await client.post(invoice, json=data, headers=reader)).status_code == 403
    assert (await client.post(invoice, json=data, headers=maker)).status_code == 204
    assert (await client.post(invoice, json=data, headers=maker)).status_code == 409
    pending = await get_report()
    assert pending["allocated_yuan"] == ["1.000000"]
    decision = MONTH + "/decision"
    approval = {"note": "核实", "decision": "approve", "revision": pending["revision"]}
    assert (await client.post(decision, json=approval, headers=maker)).status_code == 403
    assert (await client.post(decision, json=approval, headers=checker)).status_code == 204
    approved = await get_report()
    assert approved["stage"] == "approved"
    params = {"revision": approved["revision"]}
    demo = {**params, "receipt_id": "DEMO", "note": "演示不得登记过账"}
    assert (await client.post(MONTH + "/receipt", json=demo, headers=maker)).status_code == 409
    export = MONTH + "/allocation.csv"
    csv = await client.get(export, params=params, headers=reader)
    assert csv.status_code == 200 and "'=项目" in csv.text
    events = (
        await client.get(
            "/api/v1/audit/events", params={"action": "governance.export"}, headers=reader
        )
    ).json()["items"]
    assert events[0]["after"]["file_sha256"] == hashlib.sha256(csv.content).hexdigest()
    dispute = params | {"note": "部门有异议", "decision": "dispute"}
    assert (await client.post(decision, json=dispute, headers=maker)).status_code == 204
    assert (await client.get(export, params=params, headers=reader)).status_code == 409
    assert (await get_report())["stage"] == "disputed"
    await ch.insert(
        "usage_daily", [row | {"day": "2025-02-02", "project_id": "", "cost_missing_calls": 1}]
    )
    changed = await get_report()
    assert changed["stage"] == "stale"
    assert changed["missing_calls"] == 1
    assert changed["isolated_yuan"] == "1.001000"
    assert changed["coverage_percent"] == "50.0000"
    assert not changed["allocated_yuan"]


async def test_retention_requires_matching_independent_review(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    signed = idp.headers("signer", ["compliance", "platform_admin"])
    checker = idp.headers("checker", ["platform_admin"])
    auditor = idp.headers("auditor", ["auditor"])
    endpoint = RETENTION + "/review"
    checklist = "/api/v1/compliance/checklist/content_retention_period"

    async def status() -> dict[str, Any]:
        response = await client.get(RETENTION, headers=auditor)
        assert response.status_code == 200, response.text
        assert "s3_secret" not in response.text
        return dict(response.json())

    initial = await status()
    assert initial["blockers"] and not initial["reviewed"]
    data = {"revision": initial["revision"], "note": "确认期限"}
    assert (await client.post(endpoint, headers=checker, json=data)).status_code == 409
    sign = {"value": initial["policy"]["content_months"], "reference": "REVIEW-1", "note": "确认"}
    assert (await client.put(checklist, headers=signed, json=sign)).status_code == 200
    assert (await client.post(endpoint, headers=checker, json=data)).status_code == 409
    data["revision"] = (await status())["revision"]
    for headers in (signed, auditor):
        assert (await client.post(endpoint, headers=headers, json=data)).status_code == 403
    assert (await client.post(endpoint, headers=checker, json=data)).status_code == 204
    assert (await status())["reviewed"]
    revoke = await client.post(checklist + "/revoke", headers=signed, json={"note": "更新"})
    assert revoke.status_code == 200
    revoked = await status()
    assert not revoked["reviewed"] and revoked["latest"]["actor"] == "checker"


async def test_reconcile_post_replay_and_reverse(
    report_client: httpx.AsyncClient, idp: FakeIdP, ch: ClickHouse
) -> None:
    client = report_client
    maker = idp.headers("maker", ["finance"])
    checker = idp.headers("checker", ["platform_admin"])
    auditor = idp.headers("auditor", ["auditor"])
    usage = []
    lines = []
    for supplier, amount in [("A", 60), ("B", 40)]:
        dept = (
            await client.post("/api/v1/departments", headers=checker, json={"name": supplier})
        ).json()["id"]
        project = (
            await client.post(
                f"/api/v1/departments/{dept}/projects", headers=checker, json={"name": supplier}
            )
        ).json()["id"]
        usage.append(
            {
                "day": "2025-02-01",
                "principal_kind": "department",
                "principal_id": dept,
                "project_id": project,
                "token_id": "t",
                "channel_id": supplier,
                "model": "m",
                "calls": 1,
                "cost_micros": amount * 1_000_000,
                "cost_missing_calls": 0,
                "computed_at": "2025-03-01 10:00:00.000",
            }
        )
        lines.append(
            {
                "department_id": dept,
                "channel_id": supplier,
                "supplier": supplier,
                "contract_version": "2025",
                "line_no": "1",
                "currency": "CNY",
                "original": "50",
                "deduction": "0",
                "fx_rate": "1",
                "adjustment_reason": "",
            }
        )
    await ch.insert("usage_daily", usage)

    async def read() -> dict[str, Any]:
        response = await client.get(MONTH, headers=auditor)
        assert response.status_code == 200, response.text
        return dict(response.json())

    async def post(
        path: str, data: dict[str, Any], status: int = 204, who: dict[str, str] = maker
    ) -> None:
        response = await client.post(MONTH + "/" + path, headers=who, json=data)
        assert response.status_code == status, response.text

    data = {"revision": (await read())["revision"], "reference": "INV", "note": "核算"}
    await post("invoice", data | {"amount_yuan": "100"}, 409)
    await post("invoice", data | {"lines": lines})
    pending = await read()
    assert sorted(g["difference_yuan"] for g in pending["groups"]) == ["-10.000000", "10.000000"]
    decision = {"revision": pending["revision"], "note": "复核", "decision": "approve"}
    await post("decision", decision, 409, checker)
    policy = {
        "reference": "制度V1",
        "basis_points": 0,
        "revision": pending["revision"],
        "note": "严格匹配",
    }
    await post("tolerance", policy, 403, auditor)
    await post("tolerance", policy)
    latest = await read()
    assert latest["stage"] == "stale" and latest["tolerance"]["version"] > 0
    lines[0]["original"], lines[1]["original"] = "60", "40"
    await post("invoice", data | {"lines": lines, "revision": latest["revision"]})
    await post("decision", decision | {"revision": (await read())["revision"]}, 204, checker)
    approved = await read()
    assert approved["approval_id"] and approved["cutoff"]
    assert approved["tolerance"]["basis_points"] == 0
    assert approved["tolerance"]["reference"] == "制度V1"
    receipt = {"receipt_id": "ACK-1", "note": "登记凭证", "revision": approved["revision"]}
    await post("receipt", receipt, 403, auditor)
    await asyncio.gather(post("receipt", receipt), post("receipt", receipt))
    await post("receipt", receipt | {"note": "不同请求"}, 409)
    await ch.insert("usage_daily", [usage[0] | {"day": "2025-02-02"}])
    posted = await read()
    assert posted["stage"] == "posted" and posted["total_yuan"] == "100.000000"
    assert posted["approval_id"] == approved["approval_id"]
    assert posted["detail_version"] == approved["detail_version"]
    revision = {"revision": posted["revision"]}
    await post("tolerance", policy | revision, 409)
    await post("invoice", data | revision | {"lines": lines}, 409)
    await post("decision", decision | revision | {"decision": "dispute"}, 409)
    reverse = {"receipt_id": "ACK-2", "note": "冲正", "reverses": "ACK-1"} | revision
    await post("receipt", reverse | {"reverses": "UNKNOWN"}, 409)
    await post("receipt", reverse)
    await post("receipt", reverse)
    await post("receipt", receipt)
    final = await read()
    assert final["stage"] == "reversed" and final["reversal_id"] == "ACK-2"
    assert (
        await client.get(
            MONTH + "/allocation.csv", params={"revision": final["revision"]}, headers=auditor
        )
    ).status_code == 409
    for stage, amount in [("posted", 100_000_000), ("reversed", -100_000_000)]:
        log = (
            await client.get(
                "/api/v1/audit/events", params={"action": "governance." + stage}, headers=auditor
            )
        ).json()["items"]
        assert len(log) == 1 and log[0]["after"]["amount_micros"] == amount
