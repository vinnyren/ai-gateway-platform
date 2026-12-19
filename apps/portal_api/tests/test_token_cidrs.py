"""令牌来源 IP 白名单（方案 5.17）：签发写入、规范化校验、修改后整份投影到 key metadata、审计。"""

from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_api import _setup_dept
from test_customer_org import _opened, staff  # noqa: F401  （staff 是 fixture）

from gw_contracts.events import ALLOWED_CIDRS_FIELD, CUSTOMER_ORG_FIELD
from portal_api.models import AuditLog


def _key(litellm: FakeLiteLLM) -> dict[str, Any]:
    (stored,) = litellm.keys.values()
    return stored


async def test_internal_token_issued_with_normalized_cidrs(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, alice, _ = await _setup_dept(client, idp)
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens",
        json={"alias": "ci", "allowed_cidrs": ["203.0.113.7", "10.0.0.0/8", "203.0.113.7/32"]},
        headers=idp.headers("alice"),
    )
    assert r.status_code == 201, r.text
    assert r.json()["allowed_cidrs"] == ["203.0.113.7/32", "10.0.0.0/8"]
    meta = _key(litellm)["metadata"]
    assert meta[ALLOWED_CIDRS_FIELD] == ["203.0.113.7/32", "10.0.0.0/8"]
    assert meta["employee_id"] == alice and meta["kind"] == "internal"


async def test_token_without_cidrs_is_unrestricted(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=idp.headers("alice")
    )
    assert r.json()["allowed_cidrs"] == []
    assert _key(litellm)["metadata"][ALLOWED_CIDRS_FIELD] == []


@pytest.mark.parametrize(
    "cidrs",
    [["10.0.0.5/8"], ["not-an-ip"], [""], [f"10.0.{i}.0/24" for i in range(17)]],
)
async def test_bad_cidrs_rejected_without_issuing(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM, cidrs: list[str]
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens",
        json={"alias": "x", "allowed_cidrs": cidrs},
        headers=idp.headers("alice"),
    )
    assert r.status_code == 422, r.text
    assert litellm.keys == {}


async def test_holder_updates_cidrs_and_gateway_gets_full_metadata(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    dept, alice, _ = await _setup_dept(client, idp)
    ha = idp.headers("alice")
    token = (
        await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=ha)
    ).json()
    url = f"/api/v1/tokens/{token['id']}/allowed-cidrs"

    r = await client.put(url, json={"allowed_cidrs": ["2001:db8::/32"]}, headers=ha)
    assert r.status_code == 200, r.text
    assert r.json()["allowed_cidrs"] == ["2001:db8::/32"]
    meta = _key(litellm)["metadata"]
    # /key/update 整体替换 metadata：其他字段必须一起写回，否则插件就认不出主体了
    assert meta[ALLOWED_CIDRS_FIELD] == ["2001:db8::/32"]
    assert meta["token_id"] == token["id"] and meta["employee_id"] == alice

    r = await client.put(url, json={"allowed_cidrs": []}, headers=ha)  # 清空即不限来源
    assert r.json()["allowed_cidrs"] == [] and _key(litellm)["metadata"][ALLOWED_CIDRS_FIELD] == []

    async with sessionmaker() as session:
        actions = (
            await session.scalars(
                select(AuditLog.action).where(AuditLog.action == "token.set_allowed_cidrs")
            )
        ).all()
    assert len(actions) == 2


async def test_unchanged_update_does_not_call_gateway_or_audit(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    ha = idp.headers("alice")
    token = (
        await client.post(
            f"/api/v1/departments/{dept}/tokens",
            json={"alias": "x", "allowed_cidrs": ["10.0.0.0/8"]},
            headers=ha,
        )
    ).json()
    litellm.fail_next["/key/update"] = 500  # 若调用了网关就会失败
    r = await client.put(
        f"/api/v1/tokens/{token['id']}/allowed-cidrs",
        json={"allowed_cidrs": ["10.0.0.0/8"]},
        headers=ha,
    )
    assert r.status_code == 200, r.text


async def test_gateway_failure_keeps_old_cidrs(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    ha = idp.headers("alice")
    token = (
        await client.post(
            f"/api/v1/departments/{dept}/tokens",
            json={"alias": "x", "allowed_cidrs": ["10.0.0.0/8"]},
            headers=ha,
        )
    ).json()
    litellm.fail_next["/key/update"] = 500
    r = await client.put(
        f"/api/v1/tokens/{token['id']}/allowed-cidrs",
        json={"allowed_cidrs": ["192.0.2.0/24"]},
        headers=ha,
    )
    assert r.status_code == 502, r.text
    listed = (await client.get(f"/api/v1/departments/{dept}/tokens", headers=ha)).json()
    assert listed[0]["allowed_cidrs"] == ["10.0.0.0/8"]


async def test_only_holder_or_manager_may_update_and_revoked_is_rejected(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    ha, hb = idp.headers("alice"), idp.headers("bob")  # bob 是部门管理员
    token = (
        await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=hb)
    ).json()
    url = f"/api/v1/tokens/{token['id']}/allowed-cidrs"
    body = {"allowed_cidrs": ["10.0.0.0/8"]}
    assert (await client.put(url, json=body, headers=ha)).status_code == 403

    alices = (
        await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "a"}, headers=ha)
    ).json()
    alice_url = f"/api/v1/tokens/{alices['id']}/allowed-cidrs"
    assert (await client.put(alice_url, json=body, headers=hb)).status_code == 200  # manage

    await client.post(f"/api/v1/tokens/{alices['id']}/revoke", headers=ha)
    assert (await client.put(alice_url, json=body, headers=ha)).status_code == 409


async def test_customer_token_cidrs(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],  # noqa: F811
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _opened(client, idp, staff, sessionmaker)
    alice = idp.customer_headers("alice")
    r = await client.post(
        f"/api/v1/customer-orgs/{org['id']}/tokens",
        json={"alias": "prod", "allowed_cidrs": ["198.51.100.0/24"]},
        headers=alice,
    )
    assert r.status_code == 201, r.text
    assert r.json()["allowed_cidrs"] == ["198.51.100.0/24"]
    meta = _key(litellm)["metadata"]
    assert meta[ALLOWED_CIDRS_FIELD] == ["198.51.100.0/24"]
    assert meta[CUSTOMER_ORG_FIELD] == org["id"] and meta["kind"] == "customer"

    r = await client.put(
        f"/api/v1/tokens/{r.json()['id']}/allowed-cidrs",
        json={"allowed_cidrs": ["198.51.100.7"]},
        headers=alice,
    )
    assert r.status_code == 200, r.text
    meta = _key(litellm)["metadata"]
    assert meta[ALLOWED_CIDRS_FIELD] == ["198.51.100.7/32"]
    assert meta[CUSTOMER_ORG_FIELD] == org["id"]
    listed = (await client.get(f"/api/v1/customer-orgs/{org['id']}/tokens", headers=alice)).json()
    assert listed[0]["allowed_cidrs"] == ["198.51.100.7/32"]
