"""使用独立数据库与 ClickHouse 的接口回归。"""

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
