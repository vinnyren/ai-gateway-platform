"""身份与凭证的跨域拒绝、历史快照和管理回执。"""

from datetime import date
from typing import Any

import httpx
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_api import _setup_dept
from test_customer_org import _opened, staff  # noqa: F401
from test_offboarding import FakeDirectory

from portal_api import audit
from portal_api.identity import monthly_review
from portal_api.issue_policy import IssuePolicy
from portal_api.offboarding import sync_staff


def test_policy_time_and_sources() -> None:
    policy = IssuePolicy(hours_from=8, hours_until=18, sources=["192.0.2.0/24"])
    actor = audit.Actor(subject="admin", realm="staff")
    assert not policy.denied(actor, [], ["192.0.2.8/32"], 8)
    assert len(policy.denied(actor, [], ["192.0.2.0/23"], 18)) == 2
    assert policy.denied(actor, [], [], 10)
    assert policy.denied(actor, [], ["::1/128"], 10)


async def test_signed_attributes_required_and_cidr_edit_checked(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dep, _, _ = await _setup_dept(client, idp)
    url = f"/api/v1/departments/{dep}"
    path = url + "/issue-policy"
    admin = idp.headers("admin", ["platform_admin"])
    holder = idp.headers("alice", groups=["dev"], amr=["pwd", "otp"])
    policy = {"mfa": True, "groups": ["dev"], "models": ["m"], "sources": ["192.0.2.0/24"]}
    change = {"policy": policy, "previous": {}, "reason": "test"}
    assert (await client.put(path, json=change, headers=holder)).status_code == 403
    trial = await client.post(path + "/simulate", json={"policy": policy}, headers=admin)
    assert len(trial.json()) == 4
    assert (await client.put(path, json=change, headers=admin)).status_code == 200
    assert (await client.put(path, json=change, headers=admin)).status_code == 409
    body = {"alias": "test", "models": ["m"], "allowed_cidrs": ["192.0.2.10"]}
    cases: list[tuple[dict[str, str], dict[str, Any]]] = [
        (holder, {"models": []}),
        (holder, {"allowed_cidrs": []}),
        (idp.headers("alice", groups=["dev"]), {}),
        (idp.headers("alice", amr=["mfa"]), {}),
    ]
    for headers, values in cases:
        assert (
            await client.post(url + "/tokens", json=body | values, headers=headers)
        ).status_code == 403
    assert not litellm.keys
    key = await client.post(url + "/tokens", json=body, headers=holder)
    assert key.status_code == 201 and key.headers["cache-control"] == "no-store"
    update = f"/api/v1/tokens/{key.json()['id']}/allowed-cidrs"
    assert (await client.put(update, headers=holder, json={"allowed_cidrs": []})).status_code == 403


async def test_monthly_review_offboarding_and_no_regrant(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
) -> None:
    dep, _, _ = await _setup_dept(client, idp)
    admin = idp.headers("admin", ["platform_admin"])
    key = (
        await client.post(
            f"/api/v1/departments/{dep}/tokens",
            headers=idp.headers("alice"),
            json={"alias": "test", "models": ["m"]},
        )
    ).json()
    async with sessionmaker() as db, db.begin():
        await monthly_review(db, True, date(2026, 1, 1))
    await sync_staff(sessionmaker, litellm.admin(), FakeDirectory({"alice": "disabled"}))
    async with sessionmaker() as db, db.begin():
        await monthly_review(db, True, date(2026, 1, 1))
    path = "/api/v1/access-review"
    assert (
        await client.get(path, headers=idp.headers("alice", ["platform_admin"]))
    ).status_code == 403
    live = await client.get(path, headers=admin)
    assert live.json()["rows"][0]["status"] == "revoked"
    assert live.json()["rows"][0]["subject_status"] == "disabled"
    assert key["key"] not in live.text
    previous = await client.get(path + "?month=2026-01-01", headers=admin)
    row = previous.json()["rows"][0]
    assert row["status"] == "active" and row["subject"] == "Alice" and row["models"] == ["m"]
    assert row["payer_id"] == dep
    assert (await client.get("/api/v1/audit/verify", headers=admin)).json()["ok"]


async def test_impact_and_suffix_isolated_by_org(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    staff: dict[str, dict[str, str]],  # noqa: F811
) -> None:
    org = await _opened(client, idp, staff, sessionmaker)
    h = idp.customer_headers("alice")
    base = f"/api/v1/customer-orgs/{org['id']}"
    key = (await client.post(base + "/tokens", headers=h, json={"alias": "app"})).json()
    path = f"/api/v1/tokens/{key['id']}"
    other = idp.customer_headers("bob", realm_access={"roles": ["platform_admin"]})
    for url in [
        path + "/impact",
        base + "/member-metrics",
        f"/api/v1/access-review?org_id={org['id']}",
    ]:
        assert (await client.get(url, headers=other)).status_code == 403
        r = await client.get(url, headers=h)
        assert r.status_code == 200 and key["key"] not in r.text
    assert (await client.get(base + "/member-metrics", headers=h)).json()[key["member_id"]][
        "active"
    ] == 1
    assert len((await client.get(path + "/impact", headers=h)).json()["days"]) == 7
    assert (await client.post(path + "/revoke?emergency_suffix=bad", headers=h)).status_code == 422
    r = await client.post(path + "/revoke?emergency_suffix=" + key["id"][-4:], headers=h)
    assert r.json()["status"] == "revoked"
    assert "已无" in (await client.get(path + "/impact", headers=h)).json()["gateway"]
