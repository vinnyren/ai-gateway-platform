"""离职断权：IdP 中禁用或删除的员工 → 停用员工、吊销全部令牌（含签发中的）→ 审计。"""

import os
import uuid
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts import token_activity, valkey
from portal_api.api import deps, routes
from portal_api.models import ApiToken, AuditLog, Employee, EmployeeStatus, TokenStatus
from portal_api.offboarding import DirectoryError, KeycloakDirectory, sync_staff
from portal_api.settings import Settings

ADMIN = "admin-sub"


class FakeDirectory:
    def __init__(self, gone: dict[str, str] | None = None, error: bool = False) -> None:
        self._gone = gone or {}
        self._error = error
        self.asked: list[str] = []

    async def gone(self, subjects: list[str]) -> dict[str, str]:
        if self._error:
            raise DirectoryError("down")
        self.asked = list(subjects)
        return {s: r for s, r in self._gone.items() if s in subjects}


async def _world(client: httpx.AsyncClient, idp: FakeIdP) -> dict[str, Any]:
    h = idp.headers(ADMIN, ["platform_admin"])
    dept = (await client.post("/api/v1/departments", json={"name": "研发部"}, headers=h)).json()
    out: dict[str, Any] = {"dept": dept["id"], "tokens": {}}
    for sub in ("alice", "bob"):
        emp = (
            await client.post(
                f"/api/v1/departments/{dept['id']}/employees",
                json={"idp_subject": sub, "display_name": sub},
                headers=h,
            )
        ).json()
        out[sub] = emp["id"]
        out["tokens"][sub] = []
        for alias in ("a", "b"):
            r = await client.post(
                f"/api/v1/departments/{dept['id']}/tokens",
                json={"alias": f"{sub}-{alias}", "employee_id": emp["id"]},
                headers=h,
            )
            assert r.status_code == 201, r.text
            out["tokens"][sub].append(r.json())
    return out


async def _tokens(
    sessionmaker: async_sessionmaker[AsyncSession], employee_id: str
) -> list[ApiToken]:
    async with sessionmaker() as session:
        return list(
            await session.scalars(
                select(ApiToken).where(ApiToken.employee_id == uuid.UUID(employee_id))
            )
        )


async def test_disabled_user_loses_all_tokens(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _world(client, idp)
    alice_hashes = {t.litellm_key_hash for t in await _tokens(sessionmaker, world["alice"])}
    assert alice_hashes <= set(litellm.keys)

    # alice 已有一条撤销过的令牌，不应再被处理
    first = world["tokens"]["alice"][0]["id"]
    r = await client.post(
        f"/api/v1/tokens/{first}/revoke", headers=idp.headers(ADMIN, ["platform_admin"])
    )
    assert r.status_code == 200

    directory = FakeDirectory({"alice": "disabled"})
    report = await sync_staff(sessionmaker, litellm.admin(), directory)
    assert sorted(directory.asked) == ["alice", "bob"]
    assert report.offboarded == [uuid.UUID(world["alice"])]
    assert report.tokens_revoked == 1
    assert not alice_hashes & set(litellm.keys)
    assert all(t.status == TokenStatus.REVOKED for t in await _tokens(sessionmaker, world["alice"]))
    # bob 不受影响
    assert all(t.status == TokenStatus.ACTIVE for t in await _tokens(sessionmaker, world["bob"]))

    async with sessionmaker() as session:
        alice = await session.get(Employee, uuid.UUID(world["alice"]))
        assert alice is not None and alice.status == EmployeeStatus.DISABLED
        actions = list(
            await session.execute(
                select(AuditLog.actor, AuditLog.action, AuditLog.note).where(
                    AuditLog.actor == "system:offboarding"
                )
            )
        )
    assert [a for _, a, _ in actions] == ["token.revoke", "employee.offboard"]
    assert "disabled" in (actions[-1][2] or "")

    # 已离职：不能再登录门户使用员工身份，也不能被签发令牌
    h = idp.headers(ADMIN, ["platform_admin"])
    r = await client.post(
        f"/api/v1/departments/{world['dept']}/tokens",
        json={"alias": "again", "employee_id": world["alice"]},
        headers=h,
    )
    assert r.status_code == 404
    me = (await client.get("/api/v1/me", headers=idp.headers("alice"))).json()
    assert me["employee"] is None

    # 再跑一次：已停用的员工不再被查询，也不重复审计
    directory = FakeDirectory({"alice": "disabled"})
    report = await sync_staff(sessionmaker, litellm.admin(), directory)
    assert directory.asked == ["bob"] and report.offboarded == []


async def test_pending_token_is_revoked_too(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """签发中途（已在 LiteLLM 生成 key、门户仍为 pending）离职，key 也要删掉。"""
    world = await _world(client, idp)
    token = world["tokens"]["bob"][0]
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(ApiToken)
            .where(ApiToken.id == uuid.UUID(token["id"]))
            .values(status=TokenStatus.PENDING, litellm_key_hash=None)
        )
    report = await sync_staff(sessionmaker, litellm.admin(), FakeDirectory({"bob": "deleted"}))
    assert report.tokens_revoked == 2
    assert not [k for k in litellm.keys.values() if k["key_alias"] == token["id"]]


async def test_gateway_failure_rolls_back_employee(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _world(client, idp)
    litellm.fail_next["/key/delete"] = 503
    report = await sync_staff(sessionmaker, litellm.admin(), FakeDirectory({"alice": "deleted"}))
    assert report.failed == [uuid.UUID(world["alice"])] and report.offboarded == []
    async with sessionmaker() as session:
        alice = await session.get(Employee, uuid.UUID(world["alice"]))
        assert alice is not None and alice.status == EmployeeStatus.ACTIVE
    assert all(t.status == TokenStatus.ACTIVE for t in await _tokens(sessionmaker, world["alice"]))

    report = await sync_staff(sessionmaker, litellm.admin(), FakeDirectory({"alice": "deleted"}))
    assert report.offboarded == [uuid.UUID(world["alice"])]


async def test_directory_failure_changes_nothing(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    await _world(client, idp)
    keys = set(litellm.keys)
    with pytest.raises(DirectoryError):
        await sync_staff(sessionmaker, litellm.admin(), FakeDirectory(error=True))
    assert set(litellm.keys) == keys


# ---- Keycloak 目录客户端 ----


def _keycloak(users: list[dict[str, Any]], lookups: dict[str, int]) -> KeycloakDirectory:
    """users：列表接口返回的用户；lookups：按 id 单查时的状态码。"""

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/protocol/openid-connect/token"):
            assert b"grant_type=client_credentials" in request.content
            return httpx.Response(200, json={"access_token": "t"})
        assert request.headers["authorization"] == "Bearer t"
        if path == "/admin/realms/staff/users":
            first = int(request.url.params["first"])
            size = int(request.url.params["max"])
            return httpx.Response(200, json=users[first : first + size])
        user_id = path.rsplit("/", 1)[1]
        code = lookups[user_id]
        return httpx.Response(code, json={"id": user_id, "enabled": True})

    directory = KeycloakDirectory(
        httpx.AsyncClient(base_url="http://kc.test", transport=httpx.MockTransport(handle)),
        "staff",
        "portal-sync",
        "secret",
    )
    directory.PAGE = 2
    return directory


async def test_keycloak_directory_pages_and_confirms_missing() -> None:
    users = [
        {"id": "u1", "enabled": True},
        {"id": "u2", "enabled": False},
        {"id": "u3", "enabled": True},
    ]
    directory = _keycloak(users, {"u4": 404, "u5": 200})
    gone = await directory.gone(["u1", "u2", "u3", "u4", "u5"])
    assert gone == {"u2": "disabled", "u4": "deleted"}


async def test_keycloak_directory_error_on_unconfirmed_missing() -> None:
    directory = _keycloak([{"id": "u1", "enabled": True}], {"u9": 503})
    with pytest.raises(DirectoryError):
        await directory.gone(["u1", "u9"])


async def test_offboarding_during_self_issue_does_not_leak_token(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """自助签发已读到员工在职，落 pending 之前离职同步完成：签发须被拒，不得留下可用 key。"""
    world = await _world(client, idp)
    original = deps.require

    async def require_then_offboard(*args: Any, **kwargs: Any) -> Any:
        roles = await original(*args, **kwargs)
        if args[-1] == "issue_own":
            report = await sync_staff(
                sessionmaker, litellm.admin(), FakeDirectory({"alice": "disabled"})
            )
            assert report.offboarded == [uuid.UUID(world["alice"])]
        return roles

    monkeypatch.setattr(routes, "require", require_then_offboard)
    r = await client.post(
        f"/api/v1/departments/{world['dept']}/tokens",
        json={"alias": "late"},
        headers=idp.headers("alice"),
    )
    assert r.status_code == 404, r.text
    tokens = await _tokens(sessionmaker, world["alice"])
    assert tokens and all(t.status == TokenStatus.REVOKED for t in tokens)
    assert not [k for k in litellm.keys.values() if k["key_alias"] == "late"]
    assert not [
        k
        for k in litellm.keys.values()
        if k.get("metadata", {}).get("employee_id") == world["alice"]
    ]


async def test_offboarding_links_running_stream_to_audit_and_duty(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    url = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not url:
        pytest.skip("requires isolated Valkey")
    world = await _world(client, idp)
    token = uuid.UUID(world["tokens"]["alice"][0]["id"])
    async with valkey.connect(url) as cache:
        try:
            assert await token_activity.begin(cache, token, "stream")
            result = await sync_staff(
                sessionmaker,
                litellm.admin(),
                FakeDirectory({"alice": "disabled"}),
                settings=Settings(gateway_valkey_url=url),
            )
            assert result.tokens_revoked == 2
            assert not await token_activity.begin(cache, token, "later")
            async with sessionmaker() as session:
                after = await session.scalar(
                    select(AuditLog.after).where(
                        AuditLog.action == "token.revoke", AuditLog.resource_id == str(token)
                    )
                )
                assert after and after["in_flight"] == 1
                notice = (
                    await session.execute(
                        text(
                            "SELECT level,summary FROM duty_receipt WHERE source='token' "
                            "AND event_key=:key"
                        ),
                        {"key": f"人员与组织断权:{token}"},
                    )
                ).one()
                assert notice.level == "P1" and "在途 1 次" in notice.summary
            await token_activity.finish(cache, token, "stream")
            assert await token_activity.observe(cache, token) == 0
        finally:
            await cache.delete(*token_activity.keys(token))


async def test_finance_cannot_browse_ops_data(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    finance = idp.headers("settlement", ["finance"])
    for path in ("channels", "catalog/products", "insights?start=2026-12-01&end=2026-12-02"):
        assert (await client.get(f"/api/v1/{path}", headers=finance)).status_code == 403, path
    assert (await client.get("/api/v1/approvals", headers=finance)).status_code == 200
