from datetime import UTC, datetime, timedelta

import httpx
from portal_fakes import FakeIdP
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_customer_org import _opened
from test_price_book_api import _content, _publish


async def test_policy_access_stale_guard_and_rate_approval(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    fin = idp.headers("fin", ["finance"])
    ops = idp.headers("ops", ["operations"])
    org = await _opened(
        client, idp, {"ops": ops, "compliance": idp.headers("cmp", ["compliance"])}, sessionmaker
    )
    await _publish(client, ops, fin, _content())
    path = f"/api/v1/customer-orgs/{org['id']}/point-wallet"
    config = dict(
        enabled=True,
        revision=0,
        rpm=60,
        concurrency=2,
        addon_first=False,
        fallback="points_cash",
        reason="仅该组织接入网关预扣",
    )
    for user in [ops, idp.customer_headers("alice"), idp.customer_headers("bob")]:
        assert (await client.put(path + "/policy", headers=user, json=config)).status_code == 403
    applied = await client.put(path + "/policy", headers=fin, json=config)
    assert applied.status_code == 200, applied.text
    assert applied.json()["policy"]["revision"] == 1
    assert (await client.put(path + "/policy", headers=fin, json=config)).status_code == 409
    root = "/api/v1/price-books"
    data = {
        "content": {**_content(), "points": {"points_per_yuan": 150}},
        "release": {
            "base": 1,
            "orgs": [org["id"]],
            "ends": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        },
        "reason": "灰度汇率",
    }
    approval = await client.post(root + "/publish-requests", json=data, headers=ops)
    assert approval.status_code == 201, approval.text
    assert (await client.get(path, headers=fin)).json()["current_version"] == 1
    review = f"/api/v1/approvals/{approval.json()['id']}/approve"
    assert (await client.post(review, json={}, headers=ops)).status_code == 403
    approved = await client.post(review, json={}, headers=fin)
    assert approved.status_code == 200, approved.text
    assert (await client.get(path, headers=fin)).json()["current_version"] == 2
    assert (await client.get(root + "/current", headers=fin)).json()["version"] == 1
    view = (await client.get(root + "/release/state", headers=fin)).json()
    assert view["active"] == 1 and view["rate"] == 150 and view["orgs"] == [org["id"]]
    assert [r["active"] for r in (await client.get(root, headers=fin)).json()] == [False, True]
    await _publish(client, ops, fin, _content())
    assert (await client.get(path, headers=fin)).json()["current_version"] == 3
    assert (await client.get(root + "/release/state", headers=fin)).json()["rate"] == 100
