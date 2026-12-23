import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI
from portal_fakes import FakeIdP
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_customer_org import _opened
from test_price_book_api import _content, _publish

from gw_contracts import point_store
from portal_api import point_maintenance


async def test_staff_trial_permissions_refund_expiry_and_monitoring(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    fin = idp.headers("fin-1", ["finance"])
    ops = idp.headers("ops-1", ["operations"])
    staff = {"ops": ops, "compliance": idp.headers("cmp-1", ["compliance"])}
    org = await _opened(client, idp, staff, sessionmaker)
    await _publish(client, ops, fin, _content())
    path = f"/api/v1/customer-orgs/{org['id']}/point-wallet"
    gift = {"kind": "gift", "request_id": str(uuid.uuid4()), "version": 1, "units": 100, "days": 3}
    for who in [ops, idp.customer_headers("alice"), idp.customer_headers("bob")]:
        assert (await client.post(f"{path}/orders", headers=who, json=gift)).status_code == 403
    assert (await client.get(path, headers=idp.customer_headers("bob"))).status_code == 403
    for _ in range(2):
        reply = await client.post(f"{path}/orders", headers=fin, json=gift)
        assert reply.status_code == 200, reply.text
        assert len(reply.json()["batches"]) == 1
    alice = (await client.get(path, headers=idp.customer_headers("alice"))).json()
    [batch] = alice["batches"]
    assert batch["remaining"] == 100
    conflict = await client.post(f"{path}/orders", headers=fin, json={**gift, "units": 300})
    assert conflict.status_code == 409
    refused = await client.post(
        f"{path}/orders",
        headers=fin,
        json={**gift, "request_id": str(uuid.uuid4()), "kind": "refund", "batch": batch["id"]},
    )
    assert refused.status_code == 409
    result = await client.post(
        f"{path}/orders",
        headers=fin,
        json={
            "request_id": str(uuid.uuid4()),
            "kind": "trial",
            "version": 1,
            "model": "chat",
            "usage": {"input_tokens": 1000},
        },
    )
    assert result.status_code == 200 and result.json()["batches"][0]["remaining"] == 70
    report = (await client.post(f"{path}/reconcile", headers=fin)).json()
    assert report["discrepancies"] == [] and report["transactions"] == 2
    now = datetime.now(UTC)
    async with sessionmaker() as session:
        engine = session.bind
        assert isinstance(engine, AsyncEngine)
        # 在途、未同步、无水位和水位过早均不得过期。每次回滚，保留原始批次供定时任务重放。
        future = now + timedelta(days=4)
        for held, synced, watermark, expired in [
            (1, 1, future, 0),
            (0, 0, future, 0),
            (0, 1, None, 0),
            (0, 1, now, 0),
            (0, 1, future, 1),
        ]:
            await session.execute(
                text("""
            INSERT INTO point_policy(org,revision,enabled,fallback,addon_first,
                                     concurrency,rpm,held,synced,observed_at)
            VALUES (:org,1,true,'block',false,0,0,:held,:synced,:observed_at)
            """),
                {"org": org["id"], "held": held, "synced": synced, "observed_at": watermark},
            )
            assert await point_store.expire(session, uuid.UUID(org["id"]), future) == expired
            await session.rollback()
        for _ in range(2):
            assert await point_maintenance.run(engine, now) == 0
        assert await point_maintenance.run(engine, now + timedelta(days=4)) == 0
        assert (
            await session.scalar(
                text("SELECT count(*) FROM customer_notification WHERE kind='points_expiring'")
            )
            == 1
        )
        assert await session.scalar(text("SELECT count(*) FROM point_txn WHERE kind='expiry'")) == 1
        assert await session.scalar(text("SELECT count(*) FROM ledger_txn")) == 0
    assert (await client.get(path, headers=fin)).json()["batches"][0]["remaining"] == 0
    assert isinstance(client._transport, httpx.ASGITransport)
    app = client._transport.app
    assert isinstance(app, FastAPI)
    app.state.settings.env = "prod"
    assert (await client.post(f"{path}/orders", headers=fin, json=gift)).status_code == 403


async def test_refill_scope_limits_stale_and_disable(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    ops = idp.headers("ops", ["operations"])
    org = await _opened(
        client, idp, {"ops": ops, "compliance": idp.headers("cmp", ["compliance"])}, sessionmaker
    )
    await _publish(client, ops, idp.headers("fin", ["finance"]), _content())
    path = f"/api/v1/customer-orgs/{org['id']}/point-wallet/refill"
    alice = idp.customer_headers("alice")
    rule = dict(version=1, enabled=True, threshold=5000, amount=1000, daily=1000, revision=0)
    assert (
        await client.put(path, headers=idp.customer_headers("bob"), json=rule)
    ).status_code == 403
    assert (await client.put(path, headers=alice, json=rule | {"daily": 999})).status_code == 422
    res = await client.put(path, headers=alice, json=rule)
    assert res.status_code == 200, res.text
    assert "模拟补充" in res.json()["outcome"]
    assert (await client.put(path, headers=alice, json=rule)).status_code == 409
    again = await client.put(path, headers=alice, json=rule | {"revision": 1})
    assert "已达当日" in again.json()["outcome"]
    off = await client.put(path, headers=alice, json=rule | {"revision": 2, "enabled": False})
    assert not off.json()["enabled"]
    assert (
        len((await client.get(path.removesuffix("/refill"), headers=alice)).json()["batches"]) == 1
    )


async def test_failure_does_not_credit_or_spam_org(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    ops = idp.headers("ops", ["operations"])
    org = await _opened(
        client, idp, {"ops": ops, "compliance": idp.headers("cmp", ["compliance"])}, sessionmaker
    )
    await _publish(client, ops, idp.headers("fin", ["finance"]), _content())
    alice = idp.customer_headers("alice")
    path = f"/api/v1/customer-orgs/{org['id']}/point-wallet"
    for revision in (0, 1):
        response = await client.put(
            path + "/refill",
            headers=alice,
            json=dict(
                revision=revision,
                version=1,
                enabled=True,
                funded=True,
                threshold=20000,
                amount=10000,
                daily=10000,
            ),
        )
        assert response.status_code == 200
        assert "余额不足" in response.json()["outcome"]
    assert not (await client.get(path, headers=alice)).json()["batches"]
    async with sessionmaker() as db:
        assert (
            await db.scalar(
                text("""
            SELECT count(*) FROM customer_notification
            WHERE customer_org_id=:org AND kind='refill_failed'
        """),
                {"org": uuid.UUID(org["id"])},
            )
            == 1
        )
