"""部门预算 maker-checker：发起 → 复核 → 门户生效 → 投影 LiteLLM team 预算。"""

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api.approvals import reapply_approved

ADMIN = "admin-sub"
FINANCE = "finance-sub"


async def _setup(client: httpx.AsyncClient, idp: FakeIdP) -> str:
    """部门 + alice（成员）+ bob（部门管理员）。"""
    h = idp.headers(ADMIN, ["platform_admin"])
    dept = (await client.post("/api/v1/departments", json={"name": "研发部"}, headers=h)).json()
    for sub in ("alice", "bob"):
        await client.post(
            f"/api/v1/departments/{dept['id']}/employees",
            json={"idp_subject": sub, "display_name": sub},
            headers=h,
        )
    bob = next(
        e
        for e in (await client.get(f"/api/v1/departments/{dept['id']}/employees", headers=h)).json()
        if e["idp_subject"] == "bob"
    )
    await client.post(
        f"/api/v1/departments/{dept['id']}/role-bindings",
        json={"employee_id": bob["id"], "role": "dept_admin"},
        headers=h,
    )
    return str(dept["id"])


async def _request(
    client: httpx.AsyncClient, idp: FakeIdP, dept: str, body: dict[str, object], sub: str = "bob"
) -> httpx.Response:
    return await client.post(
        f"/api/v1/departments/{dept}/budget-requests",
        json={"reason": "Q1 扩容"} | body,
        headers=idp.headers(sub),
    )


def _finance(idp: FakeIdP) -> dict[str, str]:
    return idp.headers(FINANCE, ["finance"])


async def test_budget_change_lifecycle(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept = await _setup(client, idp)
    r = await _request(client, idp, dept, {"amount_micros": 1_234_500_000, "period": "1mo"})
    assert r.status_code == 201, r.text
    approval = r.json()
    assert approval["status"] == "pending" and approval["maker"] == "bob"
    assert approval["current"] == {"amount_micros": None, "period": None}
    # 待审期间预算不变
    team = litellm.teams[f"dept-{dept}"]
    assert team["max_budget"] is None

    r = await client.post(
        f"/api/v1/approvals/{approval['id']}/approve", json={"note": "同意"}, headers=_finance(idp)
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied" and r.json()["checker"] == FINANCE
    assert team["max_budget"] == 1234.5 and team["budget_duration"] == "1mo"
    depts = (await client.get("/api/v1/departments", headers=idp.headers("bob"))).json()
    assert depts[0]["budget_micros"] == 1_234_500_000 and depts[0]["budget_period"] == "1mo"

    # 取消预算同样走审批
    r = await _request(client, idp, dept, {"amount_micros": None, "period": None})
    assert r.json()["current"] == {"amount_micros": 1_234_500_000, "period": "1mo"}
    await client.post(f"/api/v1/approvals/{r.json()['id']}/approve", json={}, headers=_finance(idp))
    assert team["max_budget"] is None and team["budget_duration"] is None

    report = (
        await client.get("/api/v1/audit/verify", headers=idp.headers("aud", ["auditor"]))
    ).json()
    assert report["ok"]
    # 部门 + 2 员工 + 角色；每轮审批：提交、批准、预算生效、网关生效
    assert report["checked"] == 4 + 2 * 4


async def test_maker_cannot_decide_own_request(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    dept = await _setup(client, idp)
    h = idp.headers(ADMIN, ["platform_admin"])
    r = await client.post(
        f"/api/v1/departments/{dept}/budget-requests",
        json={"amount_micros": 1_000_000, "period": "1d", "reason": "x"},
        headers=h,
    )
    approval_id = r.json()["id"]
    assert (
        await client.post(f"/api/v1/approvals/{approval_id}/approve", json={}, headers=h)
    ).status_code == 403
    assert (
        await client.post(f"/api/v1/approvals/{approval_id}/reject", json={"note": "n"}, headers=h)
    ).status_code == 403
    # 另一位平台管理员可以复核
    other = idp.headers("admin-2", ["platform_admin"])
    r = await client.post(f"/api/v1/approvals/{approval_id}/approve", json={}, headers=other)
    assert r.json()["status"] == "applied"


async def test_database_forbids_maker_as_checker(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with sessionmaker() as session:
        with pytest.raises(IntegrityError, match="maker_is_not_checker"):
            await session.execute(
                text(
                    "INSERT INTO approval (id, type, target_type, target_id, payload, reason,"
                    " status, maker, checker) VALUES (gen_random_uuid(), 't', 't', 'x', '{}',"
                    " 'r', 'approved', 'same', 'same')"
                )
            )


async def test_permissions(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    dept = await _setup(client, idp)
    body = {"amount_micros": 1_000_000, "period": "1w"}
    assert (await _request(client, idp, dept, body, sub="alice")).status_code == 403
    r = await _request(client, idp, dept, body)
    approval_id = r.json()["id"]
    # 部门管理员、审计员都不能复核
    for headers in (idp.headers("bob"), idp.headers("aud", ["auditor"])):
        assert (
            await client.post(f"/api/v1/approvals/{approval_id}/approve", json={}, headers=headers)
        ).status_code == 403
    # 别的部门管理员看不到也动不了
    h = idp.headers(ADMIN, ["platform_admin"])
    other = (await client.post("/api/v1/departments", json={"name": "财务部"}, headers=h)).json()
    await client.post(
        f"/api/v1/departments/{other['id']}/employees",
        json={"idp_subject": "carol", "display_name": "carol"},
        headers=h,
    )
    carol = next(
        e
        for e in (
            await client.get(f"/api/v1/departments/{other['id']}/employees", headers=h)
        ).json()
        if e["idp_subject"] == "carol"
    )
    await client.post(
        f"/api/v1/departments/{other['id']}/role-bindings",
        json={"employee_id": carol["id"], "role": "dept_admin"},
        headers=h,
    )
    hc = idp.headers("carol")
    assert (await client.get("/api/v1/approvals", headers=hc)).json() == []
    assert (await client.get(f"/api/v1/approvals/{approval_id}", headers=hc)).status_code == 403
    assert [
        a["id"] for a in (await client.get("/api/v1/approvals", headers=idp.headers("bob"))).json()
    ] == [approval_id]
    pending = (await client.get("/api/v1/approvals?status=pending", headers=_finance(idp))).json()
    assert [a["id"] for a in pending] == [approval_id]


async def test_validation_and_single_pending(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    dept = await _setup(client, idp)
    assert (await _request(client, idp, dept, {"amount_micros": 1_000_000})).status_code == 422
    assert (
        await _request(client, idp, dept, {"amount_micros": 0, "period": "1d"})
    ).status_code == 422
    assert (
        await _request(client, idp, dept, {"amount_micros": 1, "period": "1y"})
    ).status_code == 422
    first = await _request(client, idp, dept, {"amount_micros": 1, "period": "1d"})
    assert first.status_code == 201
    assert (
        await _request(client, idp, dept, {"amount_micros": 2, "period": "1d"})
    ).status_code == 409
    r = await client.post(
        f"/api/v1/approvals/{first.json()['id']}/reject",
        json={"note": "过高"},
        headers=_finance(idp),
    )
    assert r.json()["status"] == "rejected" and r.json()["decision_note"] == "过高"
    assert (
        await _request(client, idp, dept, {"amount_micros": 2, "period": "1d"})
    ).status_code == 201


async def test_cancel(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    dept = await _setup(client, idp)
    approval_id = (await _request(client, idp, dept, {"amount_micros": 1, "period": "1d"})).json()[
        "id"
    ]
    h = idp.headers(ADMIN, ["platform_admin"])
    assert (
        await client.post(f"/api/v1/approvals/{approval_id}/cancel", headers=h)
    ).status_code == 403
    r = await client.post(f"/api/v1/approvals/{approval_id}/cancel", headers=idp.headers("bob"))
    assert r.json()["status"] == "cancelled"
    r = await client.post(
        f"/api/v1/approvals/{approval_id}/approve", json={}, headers=_finance(idp)
    )
    assert r.status_code == 409


async def test_gateway_failure_is_replayed(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    dept = await _setup(client, idp)
    approval_id = (
        await _request(client, idp, dept, {"amount_micros": 5_000_000, "period": "1d"})
    ).json()["id"]
    litellm.fail_next["/team/update"] = 503
    r = await client.post(
        f"/api/v1/approvals/{approval_id}/approve", json={}, headers=_finance(idp)
    )
    assert r.status_code == 200
    assert r.json()["status"] == "approved"  # 门户已生效，网关待重放
    assert litellm.teams[f"dept-{dept}"]["max_budget"] is None

    assert await reapply_approved(sessionmaker, litellm.admin()) == (1, 0)
    assert litellm.teams[f"dept-{dept}"]["max_budget"] == 5.0
    r = await client.get(f"/api/v1/approvals/{approval_id}", headers=_finance(idp))
    assert r.json()["status"] == "applied"
    assert await reapply_approved(sessionmaker, litellm.admin()) == (0, 0)


async def test_maintenance_reconcile_against_fake_gateway(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from portal_api import maintenance
    from portal_api.settings import Settings

    dept = await _setup(client, idp)
    approval_id = (
        await _request(client, idp, dept, {"amount_micros": 7_000_000, "period": "1w"})
    ).json()["id"]
    litellm.fail_next["/team/update"] = 503
    await client.post(f"/api/v1/approvals/{approval_id}/approve", json={}, headers=_finance(idp))

    monkeypatch.setattr(LiteLLMAdmin, "create", lambda *a, **k: litellm.admin())
    code = await maintenance.reconcile(Settings(database_url=database_url))
    assert code == 0
    assert litellm.teams[f"dept-{dept}"]["max_budget"] == 7.0


async def test_gateway_unreachable_defers_to_replay(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    dept = await _setup(client, idp)
    approval_id = (
        await _request(client, idp, dept, {"amount_micros": 3_000_000, "period": "1d"})
    ).json()["id"]

    async def unreachable() -> None:
        raise httpx.ConnectError("gateway down")

    litellm.during["/team/info"] = unreachable
    r = await client.post(
        f"/api/v1/approvals/{approval_id}/approve", json={}, headers=_finance(idp)
    )
    assert r.status_code == 200 and r.json()["status"] == "approved"

    litellm.during["/team/info"] = unreachable
    assert await reapply_approved(sessionmaker, litellm.admin()) == (0, 1)  # 计数而不是中断
    assert await reapply_approved(sessionmaker, litellm.admin()) == (1, 0)
    assert litellm.teams[f"dept-{dept}"]["max_budget"] == 3.0


async def test_projection_holds_department_lock(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """投影期间部门行被锁住，另一张审批的生效（_apply 取同一把锁）只能等投影结束。"""
    dept = await _setup(client, idp)
    approval_id = (
        await _request(client, idp, dept, {"amount_micros": 3_000_000, "period": "1d"})
    ).json()["id"]
    observed: list[str] = []

    async def try_lock_department() -> None:
        async with sessionmaker() as other:
            try:
                await other.execute(
                    text("SELECT 1 FROM department WHERE id = :id FOR UPDATE NOWAIT"), {"id": dept}
                )
                observed.append("free")
            except DBAPIError as exc:
                observed.append("locked" if "lock" in str(exc).lower() else repr(exc))
            await other.rollback()

    litellm.during["/team/update"] = try_lock_department
    r = await client.post(
        f"/api/v1/approvals/{approval_id}/approve", json={}, headers=_finance(idp)
    )
    assert r.json()["status"] == "applied"
    assert observed == ["locked"]


async def test_flow_snapshot_requires_two_distinct_reviewers(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    dept = await _setup(client, idp)
    h = idp.headers(ADMIN, ["platform_admin"])
    url = "/api/v1/approval-flows"
    policy = {"kind": "department_budget", "reviewers": 2, "review_hours": 3, "reason": "财务双审"}
    assert (await client.put(url, headers=_finance(idp), json=policy)).status_code == 403
    assert (await client.put(url, headers=h, json=policy)).status_code == 204
    assert (await client.put(url, headers=h, json=policy)).status_code == 409
    order = (await _request(client, idp, dept, {"amount_micros": 7000000, "period": "1mo"})).json()
    rows = (await client.get(url, headers=h)).json()
    old = next(r for r in rows if r["kind"] == "department_budget")
    assert (
        await client.put(url, headers=h, json={**old, "reviewers": 1, "reason": "还原"})
    ).status_code == 204
    action = f"/api/v1/approvals/{order['id']}/approve"
    body = {"note": "已核对"}
    assert (await client.post(action, headers=h, json={})).status_code == 422
    check = (await client.post(action, headers=h, json=body)).json()
    assert check["status"] == "pending" and check["first_checker"] == ADMIN
    assert (await client.post(action, headers=h, json=body)).status_code == 403
    final = (await client.post(action, headers=_finance(idp), json=body)).json()
    assert (
        final["status"] == "applied" and final["checker"] == FINANCE and final["review_hours"] == 3
    )
