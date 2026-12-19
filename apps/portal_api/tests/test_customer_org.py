"""客户组织：注册 → 合规开关＋实名后开户 → 成员与令牌；customer realm 的令牌不带任何平台权限。"""

import uuid
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM, sign_checklist
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.models import CustomerOrg, KycStatus, TokenStatus
from portal_api.projection import team_id_for_org


@pytest.fixture
def staff(idp: FakeIdP) -> dict[str, dict[str, str]]:
    return {
        "ops": idp.headers("ops-1", ["operations"]),
        "fin": idp.headers("fin-1", ["finance"]),
        "compliance": idp.headers("cmp-1", ["compliance"]),
        "admin": idp.headers("adm-1", ["platform_admin"]),
    }


async def _signup(client: httpx.AsyncClient, idp: FakeIdP, sub: str) -> dict[str, Any]:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub),
    )
    assert r.status_code == 201, r.text
    org: dict[str, Any] = r.json()
    return org


async def _verify_kyc(sessionmaker: async_sessionmaker[AsyncSession], org_id: str) -> None:
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(CustomerOrg)
            .where(CustomerOrg.id == uuid.UUID(org_id))
            .values(kyc_status=KycStatus.VERIFIED)
        )


async def _enable_onboarding(client: httpx.AsyncClient, staff: dict[str, dict[str, str]]) -> None:
    await sign_checklist(client, staff["compliance"])
    r = await client.put(
        "/api/v1/onboarding",
        json={"enabled": True, "note": "合规确认单已签"},
        headers=staff["compliance"],
    )
    assert r.status_code == 200, r.text


async def _opened(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
    sub: str = "alice",
) -> dict[str, Any]:
    org = await _signup(client, idp, sub)
    await _verify_kyc(sessionmaker, org["id"])
    await _enable_onboarding(client, staff)
    r = await client.post(f"/api/v1/customer-orgs/{org['id']}/open", headers=staff["ops"])
    assert r.status_code == 200, r.text
    opened: dict[str, Any] = r.json()
    return opened


async def test_signup_creates_pending_org_with_admin(
    client: httpx.AsyncClient, idp: FakeIdP, staff: dict[str, dict[str, str]]
) -> None:
    org = await _signup(client, idp, "alice")
    assert (org["status"], org["billing_mode"], org["price_tier"]) == (
        "pending",
        "prepaid",
        "standard",
    )
    assert org["credit_limit_micros"] == 0 and org["litellm_team_id"] is None
    me = (await client.get("/api/v1/me", headers=idp.customer_headers("alice"))).json()
    assert me["realm"] == "customer" and me["employee"] is None
    assert (me["member"]["customer_org_id"], me["member"]["role"]) == (org["id"], "org_admin")

    # 一个账号只属于一个客户组织；员工账号不能走客户注册
    again = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": "x", "display_name": "x"},
        headers=idp.customer_headers("alice"),
    )
    assert again.status_code == 409
    staff_signup = await client.post(
        "/api/v1/customer-orgs", json={"org_name": "x", "display_name": "x"}, headers=staff["ops"]
    )
    assert staff_signup.status_code == 403


async def test_customer_realm_roles_are_ignored(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    """customer realm 开放注册：令牌里自称 platform_admin 也不能获得任何平台权限。"""
    forged = idp.customer_headers("mallory", realm_access={"roles": ["platform_admin"]})
    me = (await client.get("/api/v1/me", headers=forged)).json()
    assert me["platform_roles"] == []
    for path in ("/api/v1/customer-orgs", "/api/v1/price-books", "/api/v1/approvals"):
        r = await client.get(path, headers=forged)
        assert r.status_code == 403 or r.json() == [], path
    assert (await client.get("/api/v1/departments", headers=forged)).json() == []


async def test_customer_subject_never_resolves_to_an_employee(
    client: httpx.AsyncClient, idp: FakeIdP, staff: dict[str, dict[str, str]]
) -> None:
    dept = (
        await client.post("/api/v1/departments", json={"name": "研发部"}, headers=staff["admin"])
    ).json()
    await client.post(
        f"/api/v1/departments/{dept['id']}/employees",
        json={"idp_subject": "same-sub", "display_name": "员工"},
        headers=staff["admin"],
    )
    as_customer = idp.customer_headers("same-sub")
    assert (await client.get("/api/v1/me", headers=as_customer)).json()["employee"] is None
    r = await client.post(
        f"/api/v1/departments/{dept['id']}/tokens", json={"alias": "x"}, headers=as_customer
    )
    assert r.status_code == 403


async def test_open_requires_onboarding_flag_and_kyc(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _signup(client, idp, "alice")
    open_url = f"/api/v1/customer-orgs/{org['id']}/open"

    r = await client.post(open_url, headers=staff["ops"])
    assert r.status_code == 409 and "onboarding" in r.text
    # 开户开关只归合规
    for who in ("ops", "admin"):
        r = await client.put(
            "/api/v1/onboarding", json={"enabled": True, "note": "x"}, headers=staff[who]
        )
        assert r.status_code == 403
    await _enable_onboarding(client, staff)
    assert (await client.get("/api/v1/onboarding", headers=staff["ops"])).json()["enabled"]

    r = await client.post(open_url, headers=staff["ops"])
    assert r.status_code == 409 and "real-name" in r.text
    await _verify_kyc(sessionmaker, org["id"])
    # 客户自己不能开户
    assert (await client.post(open_url, headers=idp.customer_headers("alice"))).status_code == 403

    r = await client.post(open_url, headers=staff["ops"])
    assert r.status_code == 200, r.text
    opened = r.json()
    team_id = team_id_for_org(uuid.UUID(org["id"]))
    assert opened["status"] == "active" and opened["litellm_team_id"] == team_id
    assert litellm.teams[team_id]["metadata"] == {
        "gw_customer_org_id": org["id"],
        "kind": "customer",
        "price_tier": "standard",
        "gw_local_traces_only": False,
    }
    changed = await client.put(
        "/api/v1/customer-management/" + org["id"],
        headers=staff["ops"],
        json={
            "name": org["name"],
            "attribution_alias": "crm",
            "require_attribution": False,
            "local_traces_only": True,
            "note": "客户要求退出外部追踪",
        },
    )
    assert changed.status_code == 200, changed.text
    assert litellm.teams[team_id]["metadata"]["gw_local_traces_only"] is True
    assert (await client.post(open_url, headers=staff["ops"])).status_code == 409


async def test_tokens_members_and_revocation(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    pending = await _signup(client, idp, "zed")
    r = await client.post(
        f"/api/v1/customer-orgs/{pending['id']}/tokens",
        json={"alias": "early"},
        headers=idp.customer_headers("zed"),
    )
    assert r.status_code == 409  # 未开户不能签发

    org = await _opened(client, idp, staff, sessionmaker)
    base = f"/api/v1/customer-orgs/{org['id']}"
    alice, bob = idp.customer_headers("alice"), idp.customer_headers("bob")

    r = await client.post(f"{base}/tokens", json={"alias": "alice-key"}, headers=alice)
    assert r.status_code == 201, r.text
    alice_token = r.json()
    key = next(k for k in litellm.keys.values() if k["key_alias"] == alice_token["id"])
    assert key["team_id"] == team_id_for_org(uuid.UUID(org["id"]))
    assert key["metadata"] == {
        "token_id": alice_token["id"],
        "gw_customer_org_id": org["id"],
        "member_id": alice_token["member_id"],
        "kind": "customer",
        "allowed_cidrs": [],  # 未设来源 IP 白名单：不限来源
    }
    assert (key["max_budget"], key["budget_duration"]) == (5000.0, "1d")  # 日熔断上限

    # 只有管理员能加成员；成员只能给自己签发
    r = await client.post(
        f"{base}/members", json={"idp_subject": "bob", "display_name": "Bob"}, headers=alice
    )
    assert r.status_code == 201, r.text
    bob_id = r.json()["id"]
    r = await client.post(
        f"{base}/members", json={"idp_subject": "eve", "display_name": "Eve"}, headers=bob
    )
    assert r.status_code == 403
    r = await client.post(f"{base}/tokens", json={"alias": "bob-key"}, headers=bob)
    assert r.status_code == 201
    bob_token = r.json()
    r = await client.post(
        f"{base}/tokens",
        json={"alias": "for-alice", "member_id": alice_token["member_id"]},
        headers=bob,
    )
    assert r.status_code == 403
    r = await client.post(
        f"{base}/tokens", json={"alias": "for-bob", "member_id": bob_id}, headers=alice
    )
    assert r.status_code == 201

    # 成员只看到自己的令牌，管理员看到全部
    assert {t["alias"] for t in (await client.get(f"{base}/tokens", headers=bob)).json()} == {
        "bob-key",
        "for-bob",
    }
    assert len((await client.get(f"{base}/tokens", headers=alice)).json()) == 3

    # 别的客户组织、员工都碰不到这个组织
    other = await _opened(client, idp, staff, sessionmaker, sub="carol")
    carol = idp.customer_headers("carol")
    assert (await client.get(base, headers=carol)).status_code == 403
    assert (
        await client.post(f"/api/v1/tokens/{alice_token['id']}/revoke", headers=carol)
    ).status_code == 403
    assert (
        await client.get(f"/api/v1/customer-orgs/{other['id']}", headers=alice)
    ).status_code == 403

    # 成员吊销自己的令牌
    r = await client.post(f"/api/v1/tokens/{bob_token['id']}/revoke", headers=bob)
    assert r.status_code == 200 and r.json()["status"] == "revoked"

    # 停用成员：其全部令牌一并吊销、key 删除，之后不能再签发
    r = await client.post(f"{base}/members/{bob_id}/disable", json={"note": "离职"}, headers=alice)
    assert r.status_code == 200 and r.json()["status"] == "disabled"
    bob_tokens = [
        t
        for t in (await client.get(f"{base}/tokens", headers=alice)).json()
        if t["member_id"] == bob_id
    ]
    assert {t["status"] for t in bob_tokens} == {TokenStatus.REVOKED}
    assert not [k for k in litellm.keys.values() if k["metadata"].get("member_id") == bob_id]
    r = await client.post(f"{base}/tokens", json={"alias": "again"}, headers=bob)
    assert r.status_code == 403


async def test_price_tier_follows_price_book(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _opened(client, idp, staff, sessionmaker)
    url = f"/api/v1/customer-orgs/{org['id']}/price-tier"
    assert (
        await client.put(url, json={"tier": "vip", "note": "签约"}, headers=staff["ops"])
    ).status_code == 422  # 尚无价目表

    rule = {"currency": "CNY", "input": 1, "output": 1}
    content = {
        "tiers": {"standard": 1_000_000, "vip": 900_000},
        "models": {"chat": {"base_cost": rule, "ratio_ppm": 1_000_000}},
    }
    r = await client.post(
        "/api/v1/price-books/publish-requests",
        json={"content": content, "reason": "首版"},
        headers=staff["ops"],
    )
    await client.post(f"/api/v1/approvals/{r.json()['id']}/approve", json={}, headers=staff["fin"])

    assert (
        await client.put(url, json={"tier": "gold", "note": "x"}, headers=staff["ops"])
    ).status_code == 422
    assert (
        await client.put(
            url, json={"tier": "vip", "note": "x"}, headers=idp.customer_headers("alice")
        )
    ).status_code == 403
    r = await client.put(url, json={"tier": "vip", "note": "签约"}, headers=staff["ops"])
    assert r.status_code == 200 and r.json()["price_tier"] == "vip"
    team = litellm.teams[team_id_for_org(uuid.UUID(org["id"]))]
    assert team["metadata"]["price_tier"] == "vip"

    # 审批前客户绑定关系可能已变，生效时再次检查。
    content["tiers"] = {"standard": 1_000_000}
    draft = await client.post(
        "/api/v1/price-books/publish-requests",
        json={"content": content, "reason": "停止旧等级"},
        headers=staff["ops"],
    )
    assert draft.status_code == 201
    approve_url = f"/api/v1/approvals/{draft.json()['id']}/approve"
    blocked = await client.post(approve_url, json={}, headers=staff["fin"])
    assert blocked.status_code == 409 and "vip" in blocked.text
    assert (await client.get("/api/v1/price-books/current", headers=staff["ops"])).json()[
        "version"
    ] == 1
    moved = await client.put(url, json={"tier": "standard", "note": "迁移"}, headers=staff["ops"])
    assert moved.status_code == 200
    assert (await client.post(approve_url, json={}, headers=staff["fin"])).status_code == 200
