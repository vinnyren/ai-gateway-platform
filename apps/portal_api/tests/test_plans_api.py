"""套餐：发布审批、下架、购买入账、订阅与额度桶、令牌限额。"""

import asyncio
import uuid
from typing import Any

import httpx
from portal_fakes import FakeIdP
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.ledger import Account, gift
from portal_api import ledger
from portal_api.models import (
    ApiToken,
    CustomerOrgStatus,
    LedgerTxnKind,
    Member,
)

PLAN: dict[str, Any] = {
    "code": "pro-month",
    "name": "专业版月包",
    "price_micros": 30_000_000,
    "duration_days": 30,
    "buckets": [
        {"models": ["chat"], "unit": "tokens", "limit": 1_000_000, "window": "rolling_5h"},
        {"models": ["*"], "unit": "requests", "limit": 100, "window": "daily"},
    ],
}


async def _publish(client: httpx.AsyncClient, idp: FakeIdP, plan: dict[str, Any]) -> httpx.Response:
    ops, fin = idp.headers("ops-1", ["operations"]), idp.headers("fin-1", ["finance"])
    r = await client.post(
        "/api/v1/plans/publish-requests", json={"plan": plan, "reason": "上新"}, headers=ops
    )
    if r.status_code != 201:
        return r
    return await client.post(f"/api/v1/approvals/{r.json()['id']}/approve", json={}, headers=fin)


async def _active_org(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    sub: str,
    gifted: int = 0,
) -> uuid.UUID:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub),
    )
    assert r.status_code == 201, r.text
    org_id = uuid.UUID(r.json()["id"])
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE customer_org SET status = :s WHERE id = :id"),
            {"s": CustomerOrgStatus.ACTIVE.value, "id": org_id},
        )
        if gifted:
            await ledger.post(
                session,
                gift(org_id, gifted),
                kind=LedgerTxnKind.GIFT,
                idempotency_key=f"test-gift:{org_id}",
                actor="test",
                customer_org_id=org_id,
            )
    return org_id


async def test_publish_retire_and_list(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    ops = idp.headers("ops-1", ["operations"])
    # 运营不能自己复核；财务不能发起
    r = await client.post(
        "/api/v1/plans/publish-requests",
        json={"plan": PLAN, "reason": "x"},
        headers=idp.headers("fin-1", ["finance"]),
    )
    assert r.status_code == 403
    bad = {**PLAN, "buckets": [{"models": ["chat"], "unit": "x", "limit": 1, "window": "daily"}]}
    r = await client.post(
        "/api/v1/plans/publish-requests", json={"plan": bad, "reason": "x"}, headers=ops
    )
    assert r.status_code == 422
    r = await _publish(client, idp, PLAN)
    assert r.status_code == 200 and r.json()["status"] == "applied", r.text
    # 编码已存在：不能再发布同名套餐
    assert (await _publish(client, idp, PLAN)).status_code == 409

    customer = idp.customer_headers("carol")
    listed = (await client.get("/api/v1/plans", headers=customer)).json()
    assert [(p["code"], p["price_micros"], len(p["buckets"])) for p in listed] == [
        ("pro-month", 30_000_000, 2)
    ]
    r = await client.post("/api/v1/plans/pro-month/retire", json={"note": "停售"}, headers=ops)
    assert r.status_code == 200 and r.json()["status"] == "retired"
    assert (await client.get("/api/v1/plans", headers=customer)).json() == []
    admin = idp.headers("adm-1", ["platform_admin"])
    r = await client.get("/api/v1/plans?include_retired=true", headers=admin)
    assert [p["status"] for p in r.json()] == ["retired"]


async def test_purchase_posts_ledger_and_creates_buckets(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    assert (await _publish(client, idp, PLAN)).status_code == 200
    free = {**PLAN, "code": "trial", "price_micros": 0, "duration_days": 7}
    assert (await _publish(client, idp, free)).status_code == 200
    poor = await _active_org(client, idp, sessionmaker, "dave", gifted=10_000_000)
    rich = await _active_org(client, idp, sessionmaker, "erin", gifted=50_000_000)

    dave, erin = idp.customer_headers("dave"), idp.customer_headers("erin")
    url = "/api/v1/customer-orgs/{}/plan-subscriptions"
    r = await client.post(url.format(poor), json={"plan_code": "pro-month"}, headers=dave)
    assert r.status_code == 402
    r = await client.post(url.format(poor), json={"plan_code": "trial"}, headers=dave)
    assert r.status_code == 201, r.text  # 免费套餐不入账
    # 别的组织的管理员不能替他人购买
    r = await client.post(url.format(rich), json={"plan_code": "pro-month"}, headers=dave)
    assert r.status_code == 403
    r = await client.post(url.format(rich), json={"plan_code": "pro-month"}, headers=erin)
    assert r.status_code == 201, r.text
    sub = r.json()
    assert [(b["unit"], b["limit_value"], b["window"]) for b in sub["buckets"]] == [
        ("tokens", 1_000_000, "rolling_5h"),
        ("requests", 100, "daily"),
    ]
    balance = (await client.get(f"/api/v1/customer-orgs/{rich}/balance", headers=erin)).json()
    assert balance["gifted_micros"] == 20_000_000
    entries = (await client.get(f"/api/v1/customer-orgs/{rich}/ledger", headers=erin)).json()
    assert entries[0]["kind"] == "plan_purchase" and entries[0]["delta_micros"] == -30_000_000

    listed = (await client.get(url.format(rich), headers=erin)).json()
    assert [s["plan_code"] for s in listed] == ["pro-month"]
    # 已下架的套餐不能再买，已购的照常有效
    ops = idp.headers("ops-1", ["operations"])
    await client.post("/api/v1/plans/pro-month/retire", json={"note": "停售"}, headers=ops)
    r = await client.post(url.format(rich), json={"plan_code": "pro-month"}, headers=erin)
    assert r.status_code == 404
    assert len((await client.get(url.format(rich), headers=erin)).json()) == 1
    async with sessionmaker() as session:
        account = await session.scalar(
            text(
                "SELECT balance_micros FROM ledger_account"
                " WHERE code = :c AND customer_org_id IS NULL"
            ),
            {"c": Account.REVENUE.value},
        )
    assert account is not None and -account >= 30_000_000


async def test_token_limits(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org_id = await _active_org(client, idp, sessionmaker, "fay")
    async with sessionmaker() as session, session.begin():
        member = await session.scalar(select(Member).where(Member.customer_org_id == org_id))
        assert member is not None
        token = ApiToken(customer_org_id=org_id, member_id=member.id, alias="t", models=[])
        session.add(token)
    url = f"/api/v1/customer-orgs/{org_id}/tokens/{token.id}/limits"
    fay = idp.customer_headers("fay")
    body = {"daily_micros": 5_000_000, "total_micros": 100_000_000, "note": "试用"}
    r = await client.put(url, json=body, headers=fay)
    assert r.status_code == 200, r.text
    assert (r.json()["limit_daily_micros"], r.json()["limit_monthly_micros"]) == (5_000_000, None)
    r = await client.put(url, json={"daily_micros": 0, "note": "x"}, headers=fay)
    assert r.status_code == 422
    # 普通成员、别的组织都不能设
    other = await _active_org(client, idp, sessionmaker, "gus")
    r = await client.put(
        f"/api/v1/customer-orgs/{other}/tokens/{token.id}/limits",
        json=body,
        headers=idp.customer_headers("gus"),
    )
    assert r.status_code == 404
    r = await client.put(url, json=body, headers=idp.customer_headers("gus"))
    assert r.status_code == 403


async def test_purchase_key_is_atomic_scoped_and_optional(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    assert (await _publish(client, idp, PLAN)).status_code == 200
    key = {"Idempotency-Key": str(uuid.uuid4())}
    body = {"plan_code": PLAN["code"]}
    org = await _active_org(client, idp, sessionmaker, "retry", gifted=120_000_000)
    customer = idp.customer_headers("retry")
    path = f"/api/v1/customer-orgs/{org}/plan-subscriptions"

    async def buy() -> httpx.Response:
        return await client.post(path, json=body, headers=customer | key)

    first, racing = await asyncio.gather(buy(), buy())
    assert first.status_code == racing.status_code == 201
    assert first.json() == racing.json() == (await buy()).json()
    balance = await client.get(f"/api/v1/customer-orgs/{org}/balance", headers=customer)
    assert balance.json()["gifted_micros"] == 90_000_000
    assert (await client.get(path, headers=customer)).json() == [first.json()]
    mismatch = await client.post(path, json={"plan_code": "different"}, headers=customer | key)
    assert mismatch.status_code == 409
    for invalid in ["", "a b", "k" * 129]:
        bad = await client.post(path, json=body, headers=customer | {"Idempotency-Key": invalid})
        assert bad.status_code == 422

    other = await _active_org(client, idp, sessionmaker, "another", gifted=30_000_000)
    second = await client.post(
        f"/api/v1/customer-orgs/{other}/plan-subscriptions",
        json=body,
        headers=idp.customer_headers("another") | key,
    )
    assert second.status_code == 201 and second.json()["id"] != first.json()["id"]
    # 新号主动再买和两次无号旧客户端购买，分别扣款。
    for headers in (customer | {"Idempotency-Key": "new"}, customer, customer):
        assert (await client.post(path, json=body, headers=headers)).status_code == 201
    assert len((await client.get(path, headers=customer)).json()) == 4
    assert (await buy()).json() == first.json()
    await client.post(
        "/api/v1/plans/pro-month/retire",
        json={"note": "停售"},
        headers=idp.headers("ops", ["operations"]),
    )
    assert (await buy()).json() == first.json()
