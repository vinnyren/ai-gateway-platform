"""门户设备撤销、会话绑定和双人故障演练。"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from portal_fakes import AUDIENCE, FakeIdP
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.auth import JwksCache, TokenVerifier
from portal_api.main import create_app
from portal_api.models import RecoveryGrant
from portal_api.settings import Settings


async def test_device_revoke_blocks_future_refresh(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    base = "/api/v1/me/sessions"
    h = idp.headers("user", sid="first")
    other = idp.headers("user", sid="second") | {"User-Agent": "other"}
    row = (await client.get(base, headers=h)).json()[0]
    assert row["current"] and not row["trusted"]
    path = f"{base}/{row['id']}"
    assert (await client.post(path + "/trust", headers=h)).status_code == 204
    assert (await client.get(base, headers=h)).json()[0]["trusted"]
    assert (
        await client.post(path + "/revoke", headers=idp.customer_headers("user"))
    ).status_code == 404
    assert (await client.post(path + "/trust", headers=other)).status_code == 403
    assert any(
        d["changed"] and d["current"] for d in (await client.get(base, headers=other)).json()
    )
    assert (await client.post(path + "/revoke", headers=other)).status_code == 204
    refresh = idp.headers("user", sid="first", jti="refreshed")
    assert (await client.get("/api/v1/me", headers=refresh)).status_code == 401
    assert len((await client.get(base, headers=other)).json()) == 1


async def test_two_person_recovery(
    sessionmaker: async_sessionmaker[AsyncSession], idp: FakeIdP
) -> None:
    issuer = "https://recovery.invalid"
    fallback = FakeIdP()

    async def fetch() -> dict[str, Any]:
        return fallback.jwks

    verifier = idp.verifier()
    verifier._by_issuer[issuer] = TokenVerifier(
        JwksCache(fetch, min_refresh=0), issuer, AUDIENCE, realm="recovery"
    )
    settings = Settings(
        recovery_issuer=issuer,
        recovery_accounts={"a": "alice", "b": "bob"},
        oidc_require_staff_mfa=True,
    )
    app = create_app(settings, sessionmaker=sessionmaker, token_verifier=verifier)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://portal"
    ) as c:
        base = "/api/v1/recovery"
        write = "/api/v1/staff/accounts"
        for subject in ("alice", "bob"):
            bad = idp.headers(subject, ["platform_admin"])
            assert (await c.get("/api/v1/me", headers=bad)).status_code == 403
            h = idp.headers(subject, ["platform_admin"], amr=["pwd", "otp"])
            assert (await c.get("/api/v1/me", headers=h)).status_code == 200
            assert (await c.get(base, headers=h)).status_code == 403

        def recovery(sub: str, sid: str, *, mfa: bool = True) -> dict[str, str]:
            return fallback.headers(
                sub, ["platform_admin"], amr=["mfa"] if mfa else [], iss=issuer, sid=sid
            )

        a = recovery("a", "one")
        b = recovery("b", "two")
        assert (await c.get(base, headers=recovery("a", "one", mfa=False))).status_code == 403
        assert (await c.get(base, headers=recovery("x", "other"))).status_code == 403
        assert (await c.get(write, headers=a)).status_code == 403
        for _ in range(2):
            assert (
                await c.post(base, headers=a, json={"reason": "受控故障演练"})
            ).status_code == 204
            uid = (await c.get(base, headers=b)).json()["grants"][0]["id"]
            approve = f"{base}/{uid}/approve"
            assert (await c.post(approve, headers=a)).status_code == 403
            assert (await c.post(approve, headers=b)).status_code == 204
            assert (await c.get(write, headers=a)).status_code == 200
            assert (await c.get(write, headers=recovery("a", "another"))).status_code == 403
            assert (await c.get(write, headers=b)).status_code == 403
            if _ == 0:
                assert (await c.post(f"{base}/{uid}/revoke", headers=b)).status_code == 204
            else:
                async with sessionmaker() as db, db.begin():
                    await db.execute(
                        update(RecoveryGrant).values(
                            expires_at=datetime.now(UTC) - timedelta(seconds=1)
                        )
                    )
            assert (await c.get(write, headers=a)).status_code == 403


async def test_backchannel_is_scoped_signed_and_idempotent(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    import time

    from sqlalchemy import func, select

    from portal_api.auth import LOGOUT_EVENT
    from portal_api.models import AuditLog

    url = "/api/v1/oidc/backchannel-logout"
    me = "/api/v1/me"
    headers = idp.headers("alice", sid="laptop")
    assert (await client.get(me, headers=headers)).status_code == 200
    event: dict[str, Any] = {
        "aud": "portal-web",
        "jti": "evt",
        "sid": "laptop",
        "events": {LOGOUT_EVENT: {}},
    }

    def form(**overrides: Any) -> dict[str, str]:
        return {"logout_token": idp.token("alice", **(event | overrides))}

    for invalid in (
        form(aud="portal"),
        form(iss="https://invalid"),
        form(events={}),
        form(sid=""),
        form(nonce="abc"),
        form(iat=int(time.time()) - 400),
        {"logout_token": FakeIdP().token("alice", **event)},
    ):
        assert (await client.post(url, data=invalid)).status_code == 400
    assert (await client.get(me, headers=headers)).status_code == 200
    for _ in range(2):
        r = await client.post(url, data=form())
        assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    async with sessionmaker() as db:
        assert (
            await db.scalar(select(func.count()).where(AuditLog.action == "session.idp_logout"))
            == 1
        )
    assert (await client.get(me, headers=headers)).status_code == 401
    assert (
        await client.get(me, headers=idp.headers("alice", sid="laptop", jti="renewed"))
    ).status_code == 401
    for unaffected in (
        idp.headers("alice", sid="phone"),
        idp.customer_headers("alice", sid="laptop"),
        idp.headers("bob", sid="laptop"),
    ):
        assert (await client.get(me, headers=unaffected)).status_code == 200
    assert (await client.post(url, data=form(sid="new", jti="early"))).status_code == 200
    assert (await client.get(me, headers=idp.headers("alice", sid="new"))).status_code == 401
