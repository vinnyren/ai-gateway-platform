"""成本分摊报表（方案 5.15）：区间汇总、分组、名称补全、权限与 CSV 导出。"""

import csv
import io
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP

from gw_contracts.clickhouse import ClickHouse
from portal_api.cost_report import yuan

ADMIN = "admin-sub"
URL = "/api/v1/reports/department-costs"


def _admin(idp: FakeIdP) -> dict[str, str]:
    return idp.headers(ADMIN, ["platform_admin"])


async def _setup(client: httpx.AsyncClient, idp: FakeIdP, name: str) -> dict[str, str]:
    """建部门、员工 bob（部门管理员）、项目与令牌，返回各 id。"""
    h = _admin(idp)
    dept = (await client.post("/api/v1/departments", json={"name": name}, headers=h)).json()
    emp = (
        await client.post(
            f"/api/v1/departments/{dept['id']}/employees",
            json={"idp_subject": f"bob-{name}", "display_name": f"Bob {name}"},
            headers=h,
        )
    ).json()
    await client.post(
        f"/api/v1/departments/{dept['id']}/role-bindings",
        json={"employee_id": emp["id"], "role": "dept_admin"},
        headers=h,
    )
    project = (
        await client.post(
            f"/api/v1/departments/{dept['id']}/projects", json={"name": "=搜索"}, headers=h
        )
    ).json()
    token = (
        await client.post(
            f"/api/v1/departments/{dept['id']}/tokens",
            json={"alias": "ci-bot", "project_id": project["id"], "employee_id": emp["id"]},
            headers=h,
        )
    ).json()
    return {
        "dept": dept["id"],
        "employee": emp["id"],
        "project": project["id"],
        "token": token["id"],
        "bob": f"bob-{name}",
    }


async def _daily(ch: ClickHouse, rows: list[dict[str, Any]]) -> None:
    base = {
        "principal_kind": "department",
        "project_id": "",
        "token_id": "tok",
        "employee_id": "",
        "model": "fake-chat",
        "channel_id": "chan-1",
        "calls": 1,
        "failed_calls": 0,
        "input_tokens": 10,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 5,
        "reasoning_tokens": 0,
        "computed_at": "2026-12-12 10:00:00.000",
    }
    await ch.insert("usage_daily", [base | r for r in rows])


@pytest.fixture
async def world(report_client: httpx.AsyncClient, idp: FakeIdP, ch: ClickHouse) -> dict[str, Any]:
    a = await _setup(report_client, idp, "研发部")
    b = await _setup(report_client, idp, "市场部")
    await _daily(
        ch,
        [
            # 研发部 12 月：项目内 2 天 + 无项目 1 天 + 另一个模型
            {
                "day": "2026-12-01",
                "principal_id": a["dept"],
                "project_id": a["project"],
                "token_id": a["token"],
                "employee_id": a["employee"],
                "calls": 3,
                "cost_micros": 1_500_000,
            },
            {
                "day": "2026-12-31",
                "principal_id": a["dept"],
                "project_id": a["project"],
                "token_id": a["token"],
                "employee_id": a["employee"],
                "calls": 2,
                "failed_calls": 1,
                "cost_micros": 250_000,
            },
            {
                "day": "2026-12-15",
                "principal_id": a["dept"],
                "model": "big",
                "cost_micros": 7,
            },
            # 研发部 11 月、1 月：不在 12 月报表内（重算时间也不计入 12 月报表）
            {
                "day": "2026-11-30",
                "principal_id": a["dept"],
                "cost_micros": 999,
                "computed_at": "2026-12-12 12:00:00.000",
            },
            {"day": "2027-01-01", "principal_id": a["dept"], "cost_micros": 999},
            # 市场部
            {
                "day": "2026-12-02",
                "principal_id": b["dept"],
                "cost_micros": 3_000_000,
                "computed_at": "2026-12-12 11:00:00.000",
            },
            # 客户令牌不进部门报表
            {
                "day": "2026-12-02",
                "principal_kind": "customer",
                "principal_id": "cust-1",
                "cost_micros": 5,
            },
        ],
    )
    return {"a": a, "b": b}


async def test_company_report_by_department(
    report_client: httpx.AsyncClient, idp: FakeIdP, world: dict[str, Any]
) -> None:
    r = await report_client.get(URL, params={"month": "2026-12"}, headers=_admin(idp))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["start"], body["end"], body["timezone"]) == (
        "2026-12-01",
        "2027-01-01",
        "Asia/Shanghai",
    )
    assert body["computed_at"].startswith("2026-12-12T11:00")  # 只看报表覆盖的汇总行
    assert [(row["label"], row["cost_micros"], row["calls"]) for row in body["rows"]] == [
        ("市场部", 3_000_000, 1),
        ("研发部", 1_750_007, 6),
    ]
    assert body["total"]["cost_micros"] == 4_750_007
    assert body["total"]["cost_yuan"] == "4.750007"
    assert body["total"]["failed_calls"] == 1


async def test_department_report_groups_and_labels(
    report_client: httpx.AsyncClient, idp: FakeIdP, world: dict[str, Any]
) -> None:
    a = world["a"]
    params = {"month": "2026-12", "department_id": a["dept"]}

    async def rows(group_by: str) -> list[tuple[str, int]]:
        r = await report_client.get(
            URL, params=params | {"group_by": group_by}, headers=_admin(idp)
        )
        assert r.status_code == 200, r.text
        return [(row["label"], row["cost_micros"]) for row in r.json()["rows"]]

    r = await report_client.get(URL, params=params, headers=_admin(idp))
    assert r.json()["computed_at"] == "2026-12-12T10:00:00Z"  # 不受其他部门、区间外影响
    r = await report_client.get(URL, params={"month": "2025-01"}, headers=_admin(idp))
    assert r.json()["computed_at"] is None and r.json()["rows"] == []
    assert await rows("project") == [("=搜索", 1_750_000), ("（未归属项目）", 7)]
    assert await rows("token") == [("ci-bot", 1_750_000), ("tok", 7)]
    assert await rows("employee") == [("Bob 研发部", 1_750_000), ("", 7)]
    assert await rows("model") == [("fake-chat", 1_750_000), ("big", 7)]
    assert await rows("day") == [
        ("2026-12-01", 1_500_000),
        ("2026-12-31", 250_000),
        ("2026-12-15", 7),
    ]
    # 自定义区间（end 不含）
    r = await report_client.get(
        URL,
        params={"start": "2026-11-30", "end": "2026-12-02", "department_id": a["dept"]},
        headers=_admin(idp),
    )
    assert r.json()["total"]["cost_micros"] == 1_500_999


async def test_permissions(
    report_client: httpx.AsyncClient, idp: FakeIdP, world: dict[str, Any]
) -> None:
    a, b = world["a"], world["b"]
    month = {"month": "2026-12"}
    bob = idp.headers(a["bob"])
    scopes = await report_client.get("/api/v1/reports/departments", headers=bob)
    assert scopes.json() == [{"id": a["dept"], "name": "研发部"}]
    # 部门管理员只能看本部门
    r = await report_client.get(URL, params=month | {"department_id": a["dept"]}, headers=bob)
    assert r.status_code == 200
    assert r.json()["total"]["cost_micros"] == 1_750_007
    assert (
        await report_client.get(URL, params=month | {"department_id": b["dept"]}, headers=bob)
    ).status_code == 403
    assert (await report_client.get(URL, params=month, headers=bob)).status_code == 403
    # 财务、审计可看全公司；普通员工不行
    for role in ("finance", "auditor"):
        r = await report_client.get(URL, params=month, headers=idp.headers("x", [role]))
        assert r.status_code == 200
    assert (
        await report_client.get(URL, params=month, headers=idp.headers("nobody"))
    ).status_code == 403


async def test_range_validation(
    report_client: httpx.AsyncClient, idp: FakeIdP, world: dict[str, Any]
) -> None:
    h = _admin(idp)
    for params in (
        {},
        {"month": "2026-13"},
        {"month": "2026-12", "start": "2026-12-01"},
        {"start": "2026-12-02", "end": "2026-12-01"},
        {"start": "2025-01-01", "end": "2026-12-01"},
        {"month": "2026-12", "group_by": "price"},
    ):
        assert (await report_client.get(URL, params=params, headers=h)).status_code == 422, params


async def test_csv_export(
    report_client: httpx.AsyncClient, idp: FakeIdP, world: dict[str, Any]
) -> None:
    a = world["a"]
    r = await report_client.get(
        URL + ".csv",
        params={"month": "2026-12", "department_id": a["dept"], "group_by": "project"},
        headers=_admin(idp),
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert (
        f"department-costs_{a['dept']}_2026-12-01_2027-01-01_project.csv"
        in (r.headers["content-disposition"])
    )
    assert r.content.startswith(b"\xef\xbb\xbf")
    lines = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert lines[0][1] == "名称" and lines[0][-1] == "成本(元)"
    assert lines[1][1] == "'=搜索"  # 公式注入被转义
    assert lines[1][-1] == "1.750000"
    assert lines[-1][1] == "合计" and lines[-1][-1] == "1.750007"


async def test_unknown_department_is_404(
    report_client: httpx.AsyncClient, idp: FakeIdP, ch: ClickHouse
) -> None:
    r = await report_client.get(
        URL,
        params={"month": "2026-12", "department_id": "00000000-0000-0000-0000-000000000000"},
        headers=_admin(idp),
    )
    assert r.status_code == 404


def test_yuan_formatting() -> None:
    assert yuan(0) == "0.000000"
    assert yuan(1) == "0.000001"
    assert yuan(12_345_678) == "12.345678"
    assert yuan(-1_500_000) == "-1.500000"


async def test_cost_access_audits_only_scope_and_counts(
    report_client: httpx.AsyncClient, idp: FakeIdP, world: dict[str, Any]
) -> None:
    department = world["a"]["dept"]
    headers = idp.headers(world["a"]["bob"])
    params = {"month": "2026-12", "department_id": department, "group_by": "project"}
    result = await report_client.get(URL, params=params, headers=headers)
    assert result.json()["total"]["cost_unknown_calls"] == 6
    csv_result = await report_client.get(URL + ".csv", params=params, headers=headers)
    assert "成本状态未知次数" in csv_result.text
    events = (
        await report_client.get(
            "/api/v1/audit/events", params={"action": "cost_report."}, headers=_admin(idp)
        )
    ).json()["items"]
    assert [e["action"] for e in events] == ["cost_report.export", "cost_report.read"]
    for event in events:
        assert event["resource_id"] == department and event["actor"] == world["a"]["bob"]
        assert event["before"] is None and event["note"] is None
        assert event["after"] == {
            "start": "2026-12-01",
            "end": "2027-01-01",
            "group_by": "project",
            "rows": 2,
        }


async def test_showback_period_and_scope(
    report_client: httpx.AsyncClient, idp: FakeIdP, world: dict[str, Any]
) -> None:
    url = "/api/v1/reports/showback"
    query = {"anchor": "2026-12-15", "cadence": "month"}
    bob = idp.headers(world["a"]["bob"])
    assert (await report_client.get(url, headers=bob, params=query)).status_code == 403
    r = await report_client.get(
        url, headers=bob, params={**query, "department_id": world["a"]["dept"]}
    )
    assert r.status_code == 200 and r.json()["total"] == "1.750007"
    assert r.json()["prior"] == "0.000999"
    r = await report_client.get(url, headers=_admin(idp), params={**query, "cadence": "week"})
    assert r.json()["start"] == "2026-12-14" and r.json()["until"] == "2026-12-21"
    assert r.json()["previous"] == "2026-12-07"
    assert (
        await report_client.get(
            url, headers=bob, params={**query, "department_id": world["b"]["dept"]}
        )
    ).status_code == 403


async def test_inbox_scope_delivery_and_unsubscribe(
    report_client: httpx.AsyncClient,
    idp: FakeIdP,
    world: dict[str, Any],
    ch: ClickHouse,
    sessionmaker: Any,
) -> None:
    from datetime import date, timedelta

    from portal_api.cost_inbox import publish

    dept = world["a"]["dept"]
    bob = idp.headers(world["a"]["bob"])
    other = idp.headers(world["b"]["bob"])
    path = f"/api/v1/reports/cost-inbox/{dept}/week"
    yes = {"enabled": True}
    assert (await report_client.put(path, headers=other, json=yes)).status_code == 403
    first = (await report_client.put(path, headers=bob, json=yes)).json()
    assert first["subscribed"] and first["report"]["until"] <= first["due"]
    assert (await report_client.put(path, headers=bob, json=yes)).json() == first
    assert not (await report_client.get(path, headers=_admin(idp))).json()["subscribed"]
    assert (await report_client.get(path, headers=other)).status_code == 403
    when = date.fromisoformat(first["due"])
    assert await publish(sessionmaker, ch, when - timedelta(days=1), "Asia/Shanghai") == 0
    assert await publish(sessionmaker, ch, when, "Asia/Shanghai") == 1
    assert await publish(sessionmaker, ch, when, "Asia/Shanghai") == 0
    newer = (await report_client.get(path, headers=bob)).json()
    assert newer["report"]["until"] == first["due"]
    assert not (await report_client.put(path, headers=bob, json={"enabled": False})).json()[
        "subscribed"
    ]
    assert not (await report_client.get(path, headers=bob)).json()["report"]


async def test_showback_calls_rechecks_department_and_redacts(
    report_client: httpx.AsyncClient, idp: FakeIdP, world: dict[str, Any], ch: ClickHouse
) -> None:
    a, b = world["a"], world["b"]
    actor = idp.headers(a["bob"])
    path = "/api/v1/reports/showback/calls"
    params = {"start": "2026-12-01", "end": "2027-01-01", "department_id": a["dept"]}
    rows = [
        {
            "principal_kind": "department",
            "principal_id": a["dept"] if i < 52 else b["dept"],
            "project_id": a["project"] if i < 51 else "",
            "call_id": f"private-call-{i}",
            "token_id": "private-key",
            "model": "cost-model",
            "channel_id": "test",
            "occurred_at": "2026-12-01 01:02:03.000",
            "cost_micros": 100,
            "cost_reported": i != 51,
            "succeeded": True,
        }
        for i in range(53)
    ]
    await ch.insert("usage_event", rows)

    async def fetch(**kw: Any) -> httpx.Response:
        return await report_client.get(path, params={**params, **kw}, headers=actor)

    result = await fetch()
    assert result.status_code == 200, result.text
    assert "private" not in result.text
    assert result.json()["count"] == 52 and result.json()["known_yuan"] == "0.005100"
    last = await fetch(page=2)
    assert len(last.json()["calls"]) == 2
    assert len({i["call_ref"] for i in result.json()["calls"] + last.json()["calls"]}) == 52
    assert (await fetch(dimension="project", key=a["project"])).json()["count"] == 51
    assert (await fetch(dimension="project", key="")).json()["calls"][0]["cost_micros"] is None
    assert (await fetch(dimension="model", key="unknown")).json()["count"] == 0
    assert (await fetch(department_id=b["dept"])).status_code == 403
    assert (await fetch(end="2027-01-02")).status_code == 422
    assert (await fetch(page=3)).status_code == 404
    assert (
        await report_client.get(path, params=params, headers=idp.customer_headers("admin"))
    ).status_code == 403
