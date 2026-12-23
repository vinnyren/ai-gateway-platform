import uuid
from datetime import UTC, datetime, timedelta

import httpx
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_api import _setup_dept

from portal_api.models import ApiToken
from portal_api.rotation import retire


async def test_rotation(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    h = idp.headers("alice")
    path = f"/api/v1/departments/{dept}/tokens"
    key = (
        await client.post(
            path,
            headers=h,
            json={
                "alias": "old",
                "models": ["m"],
                "allowed_cidrs": ["192.0.2.8"],
                "environment": "test",
                "group_name": "docs",
            },
        )
    ).json()
    uid = key["id"]
    url = f"/api/v1/tokens/{uid}/rotate"
    body = {"alias": "new", "hours": 24}
    assert (await client.post(url, json=body, headers=idp.headers("other"))).status_code == 403
    prev = next(iter(litellm.keys.values()))
    prev["rpm_limit"] = 30
    prev["blocked"] = True
    assert (await client.post(url, json=body, headers=h)).status_code == 409
    prev["blocked"] = False
    litellm.fail_next["/key/update"] = 503
    assert (await client.post(url, json=body, headers=h)).status_code == 502
    assert len(litellm.keys) == 1
    r = await client.post(url, json=body, headers=h)
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    assert len(litellm.keys) == 2
    assert prev["duration"] == "86400s"
    new = next(k for k in litellm.keys.values() if k["key_alias"] == r.json()["id"])
    assert new["rpm_limit"] == 30
    assert new["metadata"]["allowed_cidrs"] == ["192.0.2.8/32"]
    assert new["metadata"]["portal_policy"]["environment"] == "test"
    assert (await client.post(url, json=body, headers=h)).status_code == 409
    async with sessionmaker() as db, db.begin():
        await db.execute(
            update(ApiToken)
            .where(ApiToken.id == uuid.UUID(uid))
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    assert await retire(sessionmaker, litellm.admin()) == 0
    assert list(litellm.keys.values()) == [new]
    assert (await client.get(path, headers=h)).json()[0]["status"] == "revoked"


async def test_temporary_key(client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    h = idp.headers("alice")
    path = f"/api/v1/departments/{dept}/tokens"
    body = {"alias": "short", "ttl_minutes": 5}
    assert (await client.post(path, json=body, headers=h)).status_code == 422
    for group in ["*", "gw-public", "all-team-models", "all-proxy-models"]:
        r = await client.post(path, json=body | {"models": ["m", group]}, headers=h)
        assert r.status_code == 422
    r = await client.post(path, json=body | {"models": ["m"]}, headers=h)
    assert r.status_code == 201
    assert r.json()["temporary"]
    key = next(iter(litellm.keys.values()))
    assert 298 <= int(key["duration"][:-1]) <= 300
    assert key["models"] == ["m"]
    assert (
        await client.post(f"/api/v1/tokens/{r.json()['id']}/revoke", headers=h)
    ).status_code == 200
    assert not litellm.keys


async def test_no_grace_replacement(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    h = idp.headers("alice")
    key = (
        await client.post(
            f"/api/v1/departments/{dept}/tokens",
            headers=h,
            json={"alias": "urgent", "models": ["m"]},
        )
    ).json()
    uid = key["id"]
    url = f"/api/v1/tokens/{uid}/rotate"
    body = {"alias": "new", "hours": 0}
    assert (await client.post(url, headers=h, json=body)).status_code == 422
    assert len(litellm.keys) == 1
    replacement = await client.post(url, headers=h, json={**body, "emergency_suffix": uid[-4:]})
    assert replacement.status_code == 201 and replacement.headers["cache-control"] == "no-store"
    assert len(litellm.keys) == 1
    assert next(iter(litellm.keys.values()))["key_alias"] == replacement.json()["id"]
    assert (
        await client.post(url, headers=h, json={**body, "emergency_suffix": uid[-4:]})
    ).status_code == 409
