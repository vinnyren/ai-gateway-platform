from datetime import UTC, datetime

import httpx
from portal_fakes import FakeIdP
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_plans_api import _active_org
from test_price_book_api import _content, _publish

from portal_api.models import ApiToken, Member, TokenStatus, UsageRecord


async def test_partner_scope_cap_and_settlement(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org = await _active_org(client, idp, sessionmaker, "a")
    other = await _active_org(client, idp, sessionmaker, "b")
    a = idp.customer_headers("a")
    b = idp.customer_headers("b")
    fin = idp.headers("fin", ["finance"])
    async with sessionmaker.begin() as session:
        member = await session.scalar(select(Member).where(Member.customer_org_id == org))
        assert member
        token = ApiToken(
            customer_org_id=org,
            member_id=member.id,
            alias="demo",
            models=[],
            status=TokenStatus.ACTIVE,
        )
        session.add(token)
    path = "/api/v1/partners"
    data = dict(name="示例合作", token=str(token.id), purpose="试算", cap=100000, bps=1250)
    assert (await client.post(f"{path}/{other}/apply", headers=b, json=data)).status_code == 409
    assert (await client.post(f"{path}/{org}/apply", headers=b, json=data)).status_code == 403
    r = await client.post(f"{path}/{org}/apply", headers=a, json=data)
    assert r.status_code == 200, r.text
    assert (await client.post(f"{path}/{org}/apply", headers=a, json=data)).status_code == 409
    action = path + "/" + r.json()["id"] + "/review"
    approval = {"decision": "approve", "note": "核准"}
    assert (await client.post(action, headers=a, json=approval)).status_code == 403
    assert (await client.post(action, headers=fin, json=approval)).status_code == 200
    assert (await client.post(action, headers=fin, json=approval)).status_code == 409
    change = f"/api/v1/customer-orgs/{org}/tokens/{token.id}/limits"
    assert (await client.put(change, headers=a, json={"note": "调整"})).status_code == 409
    async with sessionmaker.begin() as session:
        session.add(
            UsageRecord(
                settle_key="partner",
                call_id="test",
                customer_org_id=org,
                token_id=str(token.id),
                model="chat",
                channel_id="a",
                usage={},
                usage_source="reported",
                succeeded=True,
                price_tier="standard",
                bill_micros=8801,
                occurred_at=datetime.now(UTC),
            )
        )
    report = (await client.get(path, headers=a, params={"org_id": str(org)})).json()["apps"][0]
    result = await client.get(path + "/business", headers=fin)
    assert result.status_code == 200, result.text
    assert result.json()["channels"][0]["margin"] is None
    assert result.json()["active"] == 1
    assert (await client.get(path + "/business", headers=a)).status_code == 403
    assert report["share"] == 1100 and report["live_cap"] == 100000
    assert not (await client.get(path, headers=b, params={"org_id": str(other)})).json()["apps"]
    assert (
        await client.post(action, headers=fin, json=approval | {"decision": "end"})
    ).status_code == 200
    assert (await client.put(change, headers=a, json={"note": "调整"})).status_code == 200
    await _publish(client, idp.headers("ops", ["operations"]), fin, _content())
    invite = dict(sponsor=str(org), points=8, days=9)
    assert (await client.post(path + "/invites", headers=a, json=invite)).status_code == 403
    code = (await client.post(path + "/invites", headers=fin, json=invite)).json()["id"]
    assert (await client.post(f"{path}/{org}/invites/{code}", headers=a)).status_code == 409
    claim = f"{path}/{other}/invites/{code}"
    assert (await client.post(claim, headers=b)).status_code == 200
    assert (await client.post(claim, headers=b)).status_code == 409
    for who, oid in ((a, org), (b, other)):
        wallet = (await client.get(f"/api/v1/customer-orgs/{oid}/point-wallet", headers=who)).json()
        assert [lot["remaining"] for lot in wallet["batches"]] == [800]
