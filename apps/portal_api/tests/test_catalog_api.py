"""前端运行时配置、模型广场（价目表 × 展示信息）与客户组织的调用明细。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from portal_fakes import FakeIdP
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.models import ApiToken, UsageRecord


def _rule(input_: int, output: int) -> dict[str, Any]:
    return {"currency": "CNY", "input": input_, "output": output}


async def _publish(client: httpx.AsyncClient, idp: FakeIdP, content: dict[str, Any]) -> None:
    r = await client.post(
        "/api/v1/price-books/publish-requests",
        json={"content": content, "reason": "上架"},
        headers=idp.headers("ops-1", ["operations"]),
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        f"/api/v1/approvals/{r.json()['id']}/approve",
        json={},
        headers=idp.headers("fin-1", ["finance"]),
    )
    assert r.status_code == 200, r.text


async def _signup(client: httpx.AsyncClient, idp: FakeIdP, sub: str) -> str:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub),
    )
    assert r.status_code == 201, r.text
    org_id: str = r.json()["id"]
    return org_id


async def test_web_config_and_marketplace(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    r = await client.get("/api/v1/web-config")  # 公开
    assert r.status_code == 200
    assert r.json()["report_timezone"] == "Asia/Shanghai"
    assert (r.json()["client_id"], r.json()["payment_channels"]) == ("portal-web", [])
    empty = (await client.get("/api/v1/marketplace")).json()
    assert (empty["price_version"], empty["models"]) == (None, [])

    org_id = await _signup(client, idp, "alice")
    await _publish(
        client,
        idp,
        {
            "fx_rates": {},
            "tiers": {"standard": 1_000_000, "vip": 900_000},
            "models": {
                "chat": {"base_cost": _rule(2_000_000, 8_000_000), "ratio_ppm": 1_500_000},
                "openai/gpt-x": {"base_cost": _rule(1_000_000, 4_000_000), "ratio_ppm": 1_000_000},
            },
            "channels": {},
            "exclusive": {org_id: {"chat": _rule(2_500_000, 10_000_000)}},
        },
    )
    ops = idp.headers("ops-1", ["operations"])
    listing = {
        "display_name": "GPT X",
        "vendor": "OpenAI",
        "description": "通用对话",
        "context_tokens": 128000,
        "capabilities": ["chat", "tools"],
        "sort_order": -1,
    }
    r = await client.put("/api/v1/model-listings/openai/gpt-x", json=listing, headers=ops)
    assert r.status_code == 200, r.text
    assert (r.json()["model"], r.json()["updated_by"]) == ("openai/gpt-x", "ops-1")
    for headers in (idp.headers("fin-1", ["finance"]), idp.customer_headers("alice")):
        r = await client.put("/api/v1/model-listings/chat", json=listing, headers=headers)
        assert r.status_code == 403
    bad = {**listing, "capabilities": ["telepathy"]}
    assert (await client.put("/api/v1/model-listings/x", json=bad, headers=ops)).status_code == 422

    market = (await client.get("/api/v1/marketplace")).json()
    assert market["price_tier"] == "standard" and market["price_version"] == 1
    assert market["models"] == []  # 定价和维护展示资料不能绕过发布
    from sqlalchemy import text

    async with sessionmaker.begin() as session:
        await session.execute(
            text(
                "INSERT INTO catalog_release(model,legacy) VALUES ('chat',true),"
                "('openai/gpt-x',true)"
            )
        )
    market = (await client.get("/api/v1/marketplace")).json()
    gpt, chat = market["models"]  # sort_order 小的在前；没有展示信息的模型只有模型名
    assert (gpt["display_name"], gpt["vendor"], gpt["capabilities"]) == (
        "GPT X",
        "OpenAI",
        ["chat", "tools"],
    )
    assert (gpt["price"]["input"], gpt["price"]["output"]) == (1_000_000, 4_000_000)
    assert (chat["display_name"], chat["vendor"]) == ("chat", None)
    assert (chat["price"]["input"], chat["price"]["output"], chat["exclusive"]) == (
        3_000_000,
        12_000_000,
        False,
    )

    # 组织视图：本组织的专属价
    own = await client.get(
        f"/api/v1/customer-orgs/{org_id}/marketplace", headers=idp.customer_headers("alice")
    )
    assert own.status_code == 200, own.text
    mine = {m["model"]: m for m in own.json()["models"]}
    assert (mine["chat"]["price"]["input"], mine["chat"]["exclusive"]) == (2_500_000, True)
    other = await client.get(
        f"/api/v1/customer-orgs/{org_id}/marketplace", headers=idp.customer_headers("mallory")
    )
    assert other.status_code == 403

    # 隐藏后广场不再列出
    r = await client.put(
        "/api/v1/model-listings/chat",
        json={"display_name": "Chat", "vendor": "自营", "hidden": True},
        headers=ops,
    )
    assert r.status_code == 200
    market = (await client.get("/api/v1/marketplace")).json()
    assert [m["model"] for m in market["models"]] == ["openai/gpt-x"]
    listings = await client.get("/api/v1/model-listings", headers=idp.headers("aud", ["auditor"]))
    assert [item["model"] for item in listings.json()] == ["openai/gpt-x", "chat"]


async def test_usage_records_scoped_to_member(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _signup(client, idp, "carol")
    base = f"/api/v1/customer-orgs/{org_id}"
    carol = idp.customer_headers("carol")
    r = await client.post(
        f"{base}/members", json={"idp_subject": "dan", "display_name": "Dan"}, headers=carol
    )
    assert r.status_code == 201, r.text
    dan_member = uuid.UUID(r.json()["id"])
    me = (await client.get("/api/v1/me", headers=carol)).json()
    carol_member = uuid.UUID(me["member"]["id"])

    now = datetime.now(UTC)
    tokens = {}
    async with sessionmaker() as session, session.begin():
        for name, member in (("carol", carol_member), ("dan", dan_member)):
            token = ApiToken(
                id=uuid.uuid4(),
                customer_org_id=uuid.UUID(org_id),
                member_id=member,
                alias=f"{name}-key",
                portal_policy={"environment": "test" if name == "dan" else "prod"},
                models=[],
            )
            session.add(token)
            tokens[name] = str(token.id)
        await session.flush()
        for i in range(3):
            for name in ("carol", "dan"):
                session.add(
                    UsageRecord(
                        settle_key=f"usage:{name}-{i}",
                        call_id=f"{name}-{i}",
                        customer_org_id=uuid.UUID(org_id),
                        token_id=tokens[name],
                        model="chat",
                        channel_id="chan-a",
                        usage={"input_tokens": 10, "output_tokens": 5},
                        usage_source="upstream",
                        succeeded=True,
                        price_tier="standard",
                        bill_micros=100 + i,
                        occurred_at=now - timedelta(minutes=10 - i),
                    )
                )

    r = await client.get(f"{base}/usage-records", headers=carol)  # 管理员看全组织
    assert r.status_code == 200, r.text
    assert [row["call_id"] for row in r.json()][:2] == ["dan-2", "carol-2"]
    assert len(r.json()) == 6
    dan = idp.customer_headers("dan")
    stats = f"{base}/usage-by-environment"
    both = [{"environment": e, "calls": 3, "bill_micros": 303} for e in ("prod", "test")]
    assert (await client.get(stats, headers=carol)).json() == both
    assert (await client.get(stats, headers=dan)).json() == both[1:]
    assert (await client.get(f"{base}/usage-records?environment=prod", headers=dan)).json() == []
    assert (await client.get(stats + "?token_id=" + tokens["carol"], headers=dan)).json() == []
    assert [
        s["environment"]
        for s in (await client.get(f"{base}/usage-records?environment=prod", headers=carol)).json()
    ] == ["prod"] * 3

    rows = (await client.get(f"{base}/usage-records?limit=2", headers=dan)).json()
    assert [row["call_id"] for row in rows] == ["dan-2", "dan-1"]
    rest = await client.get(f"{base}/usage-records?before_id={rows[-1]['id']}", headers=dan)
    assert [row["call_id"] for row in rest.json()] == ["dan-0"]
    own = await client.get(f"{base}/usage-records?call_id=dan-1", headers=dan)
    assert [r["call_id"] for r in own.json()] == ["dan-1"]
    other = await client.get(f"{base}/usage-records?call_id=carol-1", headers=dan)
    assert other.json() == []
    # 按令牌筛选不能越权：成员看别人的令牌只得到空列表
    r = await client.get(f"{base}/usage-records?token_id={tokens['carol']}", headers=dan)
    assert r.json() == []
    r = await client.get(f"{base}/usage-records", headers=idp.customer_headers("mallory"))
    assert r.status_code == 403
