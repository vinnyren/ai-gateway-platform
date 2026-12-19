"""令牌有效期（方案 6）：签发时下发 LiteLLM duration，到期显示为 expired，校验范围。"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_api import _setup_dept
from test_customer_org import _opened, staff  # noqa: F401  （staff 是 fixture）

from portal_api.models import ApiToken


def _key(litellm: FakeLiteLLM) -> dict[str, Any]:
    (stored,) = litellm.keys.values()
    return stored


async def test_internal_token_expiry_projected_as_duration(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    expires = datetime.now(UTC) + timedelta(days=30)
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens",
        json={"alias": "ci", "expires_at": expires.isoformat()},
        headers=idp.headers("alice"),
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "active"
    assert datetime.fromisoformat(body["expires_at"]) == expires
    seconds = int(_key(litellm)["duration"].removesuffix("s"))
    assert abs(seconds - 30 * 86400) <= 5


async def test_token_without_expiry_never_expires(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=idp.headers("alice")
    )
    assert r.json()["expires_at"] is None
    assert "duration" not in _key(litellm)


@pytest.mark.parametrize(
    "expires_at",
    [
        (datetime.now(UTC) - timedelta(days=1)).isoformat(),  # 过去
        (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),  # 不足 1 小时
        (datetime.now(UTC) + timedelta(days=3651)).isoformat(),  # 超过 10 年
        "2030-01-01T00:00:00",  # 不带时区
    ],
)
async def test_bad_expiry_rejected_without_issuing(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM, expires_at: str
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens",
        json={"alias": "x", "expires_at": expires_at},
        headers=idp.headers("alice"),
    )
    assert r.status_code == 422, r.text
    assert litellm.keys == {}


async def test_customer_token_expiry_and_expired_status(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],  # noqa: F811
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _opened(client, idp, staff, sessionmaker)
    alice = idp.customer_headers("alice")
    expires = datetime.now(UTC) + timedelta(days=7)
    r = await client.post(
        f"/api/v1/customer-orgs/{org['id']}/tokens",
        json={"alias": "prod", "expires_at": expires.isoformat()},
        headers=alice,
    )
    assert r.status_code == 201, r.text
    token_id = r.json()["id"]
    assert int(_key(litellm)["duration"].removesuffix("s")) > 6 * 86400

    # 时间走到有效期之后：对外显示为 expired，不能再改白名单（网关已拒绝该 key）
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(ApiToken)
            .where(ApiToken.id == token_id)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    listed = (await client.get(f"/api/v1/customer-orgs/{org['id']}/tokens", headers=alice)).json()
    assert listed[0]["status"] == "expired"
    r = await client.put(
        f"/api/v1/tokens/{token_id}/allowed-cidrs",
        json={"allowed_cidrs": ["10.0.0.0/8"]},
        headers=alice,
    )
    assert r.status_code == 409
    # 已过期的令牌仍可吊销（删掉网关上的 key）
    r = await client.post(f"/api/v1/tokens/{token_id}/revoke", headers=alice)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "revoked"
