import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI
from portal_fakes import FakeIdP
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_customer_org import _opened
from test_price_book_api import _content, _publish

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
