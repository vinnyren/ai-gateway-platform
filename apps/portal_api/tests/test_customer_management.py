import csv
import io
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
from portal_fakes import FakeIdP, FakeLiteLLM, sign_checklist
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.models import CustomerOrg, KycStatus, UsageRecord

ROOT = "/api/v1/customer-management"
NOTE = {"note": "接入测试"}


def create(index: int) -> dict[str, object]:
    return dict(
        name=f"客户{index}",
        attribution_alias=f"customer-{index}",
        require_attribution=True,
        admin_subject=f"owner-{index}",
        admin_alias="owner",
        admin_name="管理员",
        **NOTE,
    )


async def test_hierarchy_has_no_five_entity_limit(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    ops = idp.headers("ops", ["operations"])
    admin = idp.headers("admin", ["platform_admin"])
    finance = idp.headers("finance", ["finance"])
    compliance = idp.headers("compliance", ["compliance"])
    assert (await client.get(ROOT, headers=idp.customer_headers("owner-0"))).status_code == 403
    assert (await client.post(ROOT, json=create(1), headers=finance)).status_code == 403
    await sign_checklist(client, compliance)
    r = await client.put("/api/v1/onboarding", json={"enabled": True, **NOTE}, headers=compliance)
    assert r.is_success
    ids = []
    for i in range(6):
        r = await client.post(ROOT, headers=ops, json=create(i))
        assert r.status_code == 201, r.text
        org_id = r.json()["id"]
        ids.append(org_id)
        url = f"/api/v1/customer-orgs/{org_id}/open"
        if not i:
            assert (await client.post(url, headers=ops)).status_code == 409
        async with sessionmaker() as session, session.begin():
            await session.execute(
                update(CustomerOrg)
                .where(CustomerOrg.id == UUID(org_id))
                .values(kyc_status=KycStatus.VERIFIED)
            )
        assert (await client.post(url, headers=ops)).is_success
        assert litellm.teams[f"org-{org_id}"]["metadata"]["gw_customer_org_id"] == org_id
    sampling = f"/api/v1/customer-orgs/{ids[0]}/sampling"
    policy = {"percent": 25, "days": 7, "authorization": "TEST-1", "reason": "隔离验证"}
    assert (await client.post(sampling, headers=ops, json=policy)).status_code == 403
    assert (
        await client.post(sampling, headers=admin, json=policy | {"percent": 0})
    ).status_code == 422
    proposal = await client.post(sampling, headers=admin, json=policy)
    assert proposal.status_code == 201, proposal.text
    approve = "/api/v1/approvals/" + proposal.json()["id"] + "/approve"
    assert (await client.post(approve, headers=admin, json=NOTE)).status_code == 403
    decision = await client.post(approve, headers=compliance, json=NOTE)
    assert decision.is_success, decision.text
    assert litellm.teams[f"org-{ids[0]}"]["metadata"]["gw_sample_percent"] == 25
    assert len((await client.get(ROOT, headers=finance)).json()) == 6
    url = f"{ROOT}/{ids[-1]}"
    for i in range(6):
        r = await client.post(
            url + "/teams", headers=ops, json={"name": f"组{i}", "code": f"t{i}", **NOTE}
        )
        assert r.status_code == 204, r.text
    detail = (await client.get(url, headers=ops)).json()
    assert len(detail["teams"]) == 6
    for i, team in enumerate(detail["teams"]):
        body = {
            "display_name": f"成员{i}",
            "attribution_alias": f"m{i}",
            "role": "org_member",
            "idp_subject": f"member-{i}",
            "customer_team_id": team["id"],
            **NOTE,
        }
        assert (await client.post(url + "/members", headers=ops, json=body)).status_code == 403
        r = await client.post(url + "/members", headers=admin, json=body)
        assert r.status_code == 204, r.text
    assert (
        await client.post(f"{ROOT}/{ids[0]}/members", headers=admin, json=body)
    ).status_code == 404
    detail = (await client.get(url, headers=admin)).json()
    assert len(detail["members"]) == 7
    owner, first = detail["members"][:2]
    assert (
        await client.post(url + f"/members/{owner['id']}/disable", headers=admin, json=NOTE)
    ).status_code == 409
    r = await client.post(
        f"/api/v1/customer-orgs/{ids[-1]}/tokens",
        headers=idp.customer_headers("member-0"),
        json={"alias": "test"},
    )
    assert r.status_code == 201, r.text
    assert next(iter(litellm.keys.values()))["metadata"]["member_id"] == first["id"]
    assert (
        await client.post(url + f"/members/{first['id']}/disable", headers=admin, json=NOTE)
    ).is_success
    assert not litellm.keys
    assert (await client.post(url + "/close", headers=admin, json=NOTE)).is_success
    assert (await client.get(url, headers=finance)).json()["org"]["status"] == "closed"
    assert (await client.post(url + "/members", headers=admin, json=body)).status_code == 409


async def test_budget_rbac_idempotent_reset_and_versioned_export(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    ops = idp.headers("ops", ["operations"])
    fin = idp.headers("finance", ["finance"])
    org = (await client.post(ROOT, headers=ops, json=create(9))).json()
    url = f"{ROOT}/{org['id']}"
    endpoint = f"{url}/budgets/{org['id']}"
    body = {
        "expected_version": 0,
        "period": "monthly",
        "rpm": 10,
        "tpm": None,
        "cap_micros": 1000,
        "cap_centipoints": 35,
        "webhook": True,
        "operation_id": str(uuid4()),
        **NOTE,
    }
    tagged = body | {"operation_id": str(uuid4()), "tag": "ops"}
    assert (
        await client.put(endpoint, json=tagged | {"tag": "ops/other"}, headers=fin)
    ).status_code == 422
    tag_result = await client.put(endpoint, json=tagged, headers=fin)
    assert tag_result.status_code == 200 and tag_result.json()["tag"] == "ops"
    assert tag_result.json()["subject_id"] != org["id"]
    assert (await client.put(endpoint, json=body, headers=ops)).status_code == 403
    assert (await client.put(endpoint, json=body, headers=fin)).is_success
    assert (
        await client.put(endpoint, json=body | {"operation_id": str(uuid4())}, headers=fin)
    ).status_code == 409
    body.pop("cap_centipoints")  # 兼容旧客户端重置
    body.update(operation_id=str(uuid4()), expected_version=1, reset=True)
    first = await client.put(endpoint, json=body, headers=fin)
    assert first.is_success and first.json()["version"] == 2
    assert first.json()["cap_centipoints"] == 35
    assert (await client.put(endpoint, json=body, headers=fin)).json() == first.json()
    assert (
        await client.put(endpoint, json=body | {"cap_micros": 500}, headers=fin)
    ).status_code == 409
    detail = (await client.get(url, headers=ops)).json()
    assert len(detail["versions"]) == 3
    assert [v["version"] for v in detail["versions"] if v["tag"] == "ops"] == [1]
    assert [v["version"] for v in detail["versions"] if v["tag"] is None] == [2, 1]
    assert sum(h["action"].endswith(".reset") for h in detail["history"]) == 1
    at = datetime.fromisoformat(first.json()["effective_at"]).astimezone(UTC)
    async with sessionmaker() as session, session.begin():
        for i, when in enumerate([at - timedelta(milliseconds=1), at]):
            session.add(
                UsageRecord(
                    settle_key=f"r{i}",
                    call_id=str(i),
                    customer_org_id=UUID(org["id"]),
                    token_id="legacy",
                    model="=test",
                    channel_id="test",
                    usage={"input_tokens": 10},
                    usage_source="real",
                    billing_tags=["ops"],
                    point_quote={"charged": "0.01"},
                    succeeded=True,
                    price_version=1,
                    price_tier="standard",
                    bill_micros=100,
                    cost_micros=20,
                    occurred_at=at,
                    budget_at=when,
                )
            )
    month = at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")
    rows = (await client.get(url + "/usage", params={"month": month}, headers=fin)).json()
    assert sum(r["bill_micros"] for r in rows) == 200
    assert rows[0]["tags"] == "ops" and rows[0]["shadow_points"] == "0.01"
    assert (
        await client.get(url + "/usage", params={"month": month, "tag": "support"}, headers=fin)
    ).json() == []
    assert rows[-1]["org_version"] == 2 and rows[0]["org_version"] < 2
    filters = {
        "month": month,
        "tag": "ops",
        "token": "legacy",
        "channel": "test",
        "model": "=test",
        "succeeded": "true",
        "mode": "cash",
    }
    filtered = (await client.get(url + "/usage", params=filters, headers=fin)).json()
    assert sum(r["budget_micros"] for r in filtered) == 200
    for field, value in [("mode", "points"), ("channel", "missing"), ("succeeded", "false")]:
        ans = await client.get(url + "/usage", params=filters | {field: value}, headers=fin)
        assert ans.json() == []
    bad = await client.get(
        url + "/usage", params={"month": month, "since": "2000-01-01"}, headers=fin
    )
    assert bad.status_code == 422
    export = await client.get(url + "/usage.csv", params=filters, headers=fin)
    data = list(csv.reader(io.StringIO(export.text)))
    assert len(data) == 3 and data[1][2] == "'=test" and data[2][8] == "100"


async def test_team_budget_rbac_reset_and_historical_report(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    ops = idp.headers("ops", ["operations"])
    fin = idp.headers("finance", ["finance"])
    org, other = [
        (await client.post(ROOT, headers=ops, json=create(i))).json()["id"] for i in (31, 32)
    ]
    url = f"{ROOT}/{org}"
    group = {"name": "研发组", "code": "research", **NOTE}
    assert (await client.post(url + "/teams", headers=ops, json=group)).is_success
    team = (await client.get(url, headers=ops)).json()["teams"][0]["id"]
    body = dict(
        expected_version=0,
        period="daily",
        rpm=60,
        tpm=10000,
        cap_micros=5000,
        webhook=True,
        operation_id=str(uuid4()),
        **NOTE,
    )
    endpoint = f"{url}/budgets/{team}"
    assert (await client.put(endpoint, json=body, headers=ops)).status_code == 403
    assert (
        await client.put(f"{ROOT}/{other}/budgets/{team}", json=body, headers=fin)
    ).status_code == 404
    assert (
        await client.put(endpoint, json=body | {"tag": "other"}, headers=fin)
    ).status_code == 422
    saved = (await client.put(endpoint, json=body, headers=fin)).json()
    assert saved["is_team"] and saved["subject_id"] == team
    assert saved == (await client.put(endpoint, json=body, headers=fin)).json()
    reset = body | dict(operation_id=str(uuid4()), expected_version=1, reset=True)
    assert (await client.put(endpoint, json=reset | {"rpm": 70}, headers=fin)).status_code == 422
    updated = (await client.put(endpoint, json=reset, headers=fin)).json()
    assert updated["version"] == 2 and updated["reset_at"] == updated["effective_at"]
    at = datetime.fromisoformat(updated["effective_at"])
    async with sessionmaker.begin() as session:
        session.add(
            UsageRecord(
                settle_key="u",
                call_id="call",
                customer_org_id=UUID(org),
                budget_team_id=UUID(team),
                token_id="expired",
                model="chat",
                channel_id="cn-a",
                usage={},
                usage_source="real",
                succeeded=True,
                price_tier="standard",
                bill_micros=0,
                cost_micros=20,
                occurred_at=at,
                budget_at=at,
                point_quote={"wallet": True, "sale_micros": 4000},
            )
        )
    query = {"team": team, "month": at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")}
    (row,) = (await client.get(url + "/usage", params=query, headers=fin)).json()
    assert (row["team_name"], row["team_version"], row["budget_micros"]) == ("研发组", 2, 4000)
    assert not (
        await client.get(url + "/usage", params=query | {"team": str(uuid4())}, headers=fin)
    ).json()
    data = (await client.get(url + "/usage.csv", params=query, headers=fin)).text
    assert list(csv.reader(io.StringIO(data)))[1][-3:] == [team, "研发组", "2"]
    assert (await client.post(f"{url}/teams/{team}/remove", json=NOTE, headers=ops)).is_success
    assert (await client.put(endpoint, json=reset, headers=fin)).status_code == 404
    (entry,) = (await client.get(url + "/usage", params=query, headers=fin)).json()
    assert entry["team_id"] == team and entry["team_version"] == 2 and entry["team_name"] is None
