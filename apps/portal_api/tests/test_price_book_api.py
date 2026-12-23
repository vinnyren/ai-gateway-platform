"""价目表发布：运营起草 → 财务复核 → 新的不可变版本；按版本试算。"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_plans_api import _active_org

from portal_api.models import AuditLog, UsageRecord


def _rule(input_: int, output: int, currency: str = "CNY") -> dict[str, Any]:
    return {"currency": currency, "input": input_, "output": output}


def _content(ratio_ppm: int = 1_500_000) -> dict[str, Any]:
    return {
        "fx_rates": {"USD": 7_000_000},
        "tiers": {"standard": 1_000_000, "vip": 900_000},
        "models": {"chat": {"base_cost": _rule(2_000_000, 8_000_000), "ratio_ppm": ratio_ppm}},
        "channels": {"chan-a": {"model": "chat", "cost": _rule(250_000, 1_000_000, "USD")}},
        "exclusive": {"org-1": {"chat": _rule(2_500_000, 10_000_000)}},
    }


@pytest.fixture
def ops(idp: FakeIdP) -> dict[str, str]:
    return idp.headers("ops-1", ["operations"])


@pytest.fixture
def fin(idp: FakeIdP) -> dict[str, str]:
    return idp.headers("fin-1", ["finance"])


async def _publish(
    client: httpx.AsyncClient, maker: dict[str, str], checker: dict[str, str], content: Any
) -> dict[str, Any]:
    r = await client.post(
        "/api/v1/price-books/publish-requests",
        json={"content": content, "reason": "双周校准"},
        headers=maker,
    )
    assert r.status_code == 201, r.text
    r = await client.post(f"/api/v1/approvals/{r.json()['id']}/approve", json={}, headers=checker)
    assert r.status_code == 200, r.text
    approval: dict[str, Any] = r.json()
    return approval


async def test_publish_creates_immutable_versions(
    client: httpx.AsyncClient,
    ops: dict[str, str],
    fin: dict[str, str],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    assert (await client.get("/api/v1/price-books/current", headers=fin)).status_code == 404

    first = await _publish(client, ops, fin, _content())
    assert first["status"] == "applied" and first["current"] == {"version": None}
    current = (await client.get("/api/v1/price-books/current", headers=fin)).json()
    assert current["version"] == 1 and current["content"] == _content()
    assert (current["maker"], current["checker"]) == ("ops-1", "fin-1")

    second = await _publish(client, ops, fin, _content(2_000_000))
    # 复核人看到的「现行版本」就是发起时的第 1 版
    assert second["current"]["version"] == 1
    versions = (await client.get("/api/v1/price-books", headers=fin)).json()
    assert [v["version"] for v in versions] == [2, 1]
    assert (await client.get("/api/v1/price-books/1", headers=fin)).json()["content"] == _content()

    async with sessionmaker() as session:
        actions = (
            await session.scalars(
                text("SELECT action FROM audit_log WHERE resource_type = 'price_book' ORDER BY id")
            )
        ).all()
        assert actions == ["price_book_publish.apply", "price_book_publish.apply"]
        applied = await session.scalar(
            text(
                "SELECT after FROM audit_log WHERE action = 'price_book_publish.apply' "
                "ORDER BY id DESC LIMIT 1"
            )
        )
        assert applied == {"version": 2}
        assert await session.get(AuditLog, 1) is not None

    # 已发布版本不可修改、不可删除
    for sql in ("UPDATE price_book SET content = '{}'", "DELETE FROM price_book"):
        async with sessionmaker() as session:
            with pytest.raises(DBAPIError, match="immutable"):
                await session.execute(text(sql))


async def test_quote_uses_the_requested_version(
    client: httpx.AsyncClient, ops: dict[str, str], fin: dict[str, str]
) -> None:
    await _publish(client, ops, fin, _content())
    await _publish(client, ops, fin, _content(2_000_000))
    usage = {"input_tokens": 1_000_000, "output_tokens": 500_000}

    async def quote(version: str, **body: Any) -> dict[str, Any]:
        r = await client.post(
            f"/api/v1/price-books/{version}/quote", json={"usage": usage, **body}, headers=fin
        )
        assert r.status_code == 200, r.text
        result: dict[str, Any] = r.json()
        return result

    # 售价：(2 + 8×0.5) 元 × 1.5 = 9 元；VIP 再 × 0.9
    assert (await quote("1", model="chat"))["sell_micros"] == 9_000_000
    assert (await quote("1", model="chat", tier="vip"))["sell_micros"] == 8_100_000
    assert (await quote("current", model="chat")) == {
        "version": 2,
        "sell_micros": 12_000_000,
        "cost_micros": None,
    }
    # 专属价整行覆盖；成本价按渠道、经汇率折算：(0.25 + 1×0.5) 美元 × 7 = 5.25 元
    assert (await quote("1", model="chat", customer_org_id="org-1"))["sell_micros"] == 7_500_000
    assert (await quote("1", channel="chan-a"))["cost_micros"] == 5_250_000

    missing = await client.post(
        "/api/v1/price-books/1/quote", json={"usage": usage, "model": "nope"}, headers=fin
    )
    assert missing.status_code == 404


@pytest.mark.parametrize(
    "content",
    [
        {"tiers": {"vip": 900_000}},
        {**_content(), "models": {"chat": {"base_cost": _rule(1, 1, "EUR"), "ratio_ppm": 1}}},
        {**_content(), "fx_rates": {"USD": 7.1}},
    ],
)
async def test_invalid_content_is_rejected_at_submit(
    client: httpx.AsyncClient, ops: dict[str, str], content: dict[str, Any]
) -> None:
    r = await client.post(
        "/api/v1/price-books/publish-requests",
        json={"content": content, "reason": "x"},
        headers=ops,
    )
    assert r.status_code == 422, r.text


async def test_maker_checker_and_permissions(
    client: httpx.AsyncClient, idp: FakeIdP, ops: dict[str, str], fin: dict[str, str]
) -> None:
    auditor = idp.headers("aud-1", ["auditor"])
    nobody = idp.headers("someone")
    body = {"content": _content(), "reason": "首版"}
    for headers in (fin, auditor, nobody):
        r = await client.post("/api/v1/price-books/publish-requests", json=body, headers=headers)
        assert r.status_code == 403
    r = await client.post("/api/v1/price-books/publish-requests", json=body, headers=ops)
    approval_id = r.json()["id"]

    for headers, decide, cancel in (
        (ops, False, True),
        (fin, True, False),
        (auditor, False, False),
    ):
        rows = (await client.get("/api/v1/approvals", headers=headers)).json()
        assert (rows[0]["can_decide"], rows[0]["can_cancel"]) == (decide, cancel)

    # 同一时刻只有一张待审的价目表发布单
    again = await client.post("/api/v1/price-books/publish-requests", json=body, headers=ops)
    assert again.status_code == 409
    # 运营不能复核；发起人更不能复核自己
    ops_admin = idp.headers("ops-1", ["operations", "platform_admin"])
    assert (
        await client.post(f"/api/v1/approvals/{approval_id}/approve", json={}, headers=ops)
    ).status_code == 403
    assert (
        await client.post(f"/api/v1/approvals/{approval_id}/approve", json={}, headers=ops_admin)
    ).status_code == 403
    assert (
        await client.post(f"/api/v1/approvals/{approval_id}/approve", json={}, headers=fin)
    ).json()["status"] == "applied"

    assert (await client.get("/api/v1/price-books/current", headers=auditor)).status_code == 200
    assert (await client.get("/api/v1/price-books/current", headers=nobody)).status_code == 403


async def test_calibration_snapshot(
    client: httpx.AsyncClient, ops: dict[str, str], fin: dict[str, str]
) -> None:
    await _publish(client, ops, fin, _content())
    url = "/api/v1/price-books/1/calibration"
    assert (await client.get(url, headers=fin)).json() is None
    body = {
        "source": "模拟厂商价",
        "as_of": "2026-01-01",
        "models": {
            "chat": {**_rule(2_000_000, 8_000_000), "per_request": 0},
            "extra": _rule(10, 11),
        },
    }
    assert (await client.post(url, json=body, headers=fin)).status_code == 403
    invalid_rows: list[dict[str, Any]] = [
        {"as_of": "2999-01-01"},
        {"source": "   "},
        {"models": {}},
        {"models": {"chat": _rule(-1, 1)}},
    ]
    for invalid in invalid_rows:
        assert (await client.post(url, json={**body, **invalid}, headers=ops)).status_code == 422
    first = (await client.post(url, json=body, headers=ops)).json()
    assert first["compared"] == 1 and first["changed"] == 0
    assert first["missing"] == 1 and first["new"] == 1
    data = {
        **body,
        "channels": {"chan-a": _rule(250_000, 1_000_000, "CNY")},
        "models": {
            "chat": {
                **_rule(2_000_000, 8_000_000),
                "tiers": [{"when_input_tokens_gt": 32, "input": 3, "output": 9}],
            }
        },
    }
    result = (await client.post(url, json=data, headers=ops)).json()
    assert result["compared"] == result["changed"] == 2
    assert [d["changed"] for d in result["differences"]] == [["tiers"], ["currency"]]
    summary = (await client.get(url, headers=fin)).json()
    assert "differences" not in summary and summary["changed"] == 2
    assert (await client.get("/api/v1/price-books/current", headers=fin)).json()[
        "content"
    ] == _content()


async def test_shadow_points_are_versioned_and_never_replace_the_cash_quote(
    client: httpx.AsyncClient, ops: dict[str, str], fin: dict[str, str], idp: FakeIdP
) -> None:
    price = _content(1_000_000)
    price["models"]["chat"]["base_cost"] = _rule(2_000_000, 6_000_000)
    await _publish(client, ops, fin, price)
    price["points"] = {"contract_ppm": 900000, "period_ppm": 800000, "group_ppm": 950000}
    await _publish(client, ops, fin, price)
    # The same cash quote is replayable against either published point policy.
    payload = {"model": "chat", "usage": {"input_tokens": 1000, "output_tokens": 500}}
    for version, expected in [(1, "0.50"), (2, "0.34")]:
        path = f"/api/v1/price-books/{version}/quote?include_points=true"
        reply = await client.post(path, headers=fin, json=payload)
        assert reply.status_code == 200
        assert reply.json()["sell_micros"] == 5000
        assert reply.json()["points"]["charged"] == expected
    endpoint = "/api/v1/price-books/2/points-replay"
    assert (await client.get(endpoint, headers=idp.headers("nobody", []))).status_code == 403
    response = await client.get(endpoint, headers=fin)
    assert response.status_code == 200
    assert response.json()["examined"] == 0 and response.json()["version"] == 2
    price["points"] = {"points_per_yuan": 0}
    r = await client.post(
        "/api/v1/price-books/publish-requests",
        headers=ops,
        json={"content": price, "reason": "invalid"},
    )
    assert r.status_code == 422


async def test_point_replay_prices_produced_members_and_ignores_final_alias_tokens(
    client: httpx.AsyncClient,
    ops: dict[str, str],
    fin: dict[str, str],
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
) -> None:
    org = await _active_org(client, idp, sessionmaker, "replay")
    price = _content(1_000_000)
    price["models"]["chat"]["base_cost"]["per_request"] = 10_000
    await _publish(client, ops, fin, price)
    async with sessionmaker.begin() as db:
        await db.execute(text("INSERT INTO catalog_release(model) VALUES ('chat')"))
        await db.execute(
            text("INSERT INTO bundle_manifest(model,config) VALUES('chat',CAST(:config AS jsonb))"),
            {"config": json.dumps({"audience": "all"})},
        )
        db.add(
            UsageRecord(
                settle_key="replay",
                call_id="call",
                customer_org_id=org,
                token_id="key",
                model="chat",
                channel_id="chan-a",
                usage={"input_tokens": 1_000},
                usage_source="real",
                succeeded=True,
                price_tier="standard",
                price_version=1,
                bill_micros=0,
                point_quote={"wallet": True, "micros": 5_000},
                occurred_at=datetime.now(UTC),
            )
        )
        await db.execute(
            text("""
            INSERT INTO bundle_settlement(settle_key,model,version,price_version,at,mode,
              fixed_micros,sale_micros,threshold_bps,stages)
            VALUES('replay','chat','1',1,now(),'点点',10000,5000,-1500,CAST(:stages AS jsonb))
        """),
            {"stages": json.dumps([{"produced": ok} for ok in (True, False, True)])},
        )
    manual = await client.post(
        f"/api/v1/customer-orgs/{org}/point-wallet/orders",
        headers=fin,
        json={
            "version": 1,
            "request_id": str(uuid.uuid4()),
            "kind": "trial",
            "model": "chat",
            "usage": {"input_tokens": 1000},
        },
    )
    assert manual.status_code == 409 and "组合模型" in manual.text
    for ok, expected in ((True, 10_000), (False, 0)):
        quote = await client.post(
            "/api/v1/price-books/1/quote",
            headers=fin,
            json={"model": "chat", "usage": {"input_tokens": 1_000}, "succeeded": ok},
        )
        assert quote.status_code == 200, quote.text
        assert quote.json()["sell_micros"] == expected
    result = await client.get("/api/v1/price-books/1/points-replay", headers=fin)
    assert result.status_code == 200, result.text
    report = result.json()
    assert report["original_micros"] == report["replay_micros"] == 5_000
    assert report["ledger_mismatch"] == 0 and report["matched"] == 1
    price["models"]["chat"]["base_cost"]["per_request"] = 20_000
    preview = "/api/v1/price-books/impact"
    draft = {"content": price, "release": {"base": 1, "orgs": [str(org)]}}
    assert (await client.post(preview, headers=fin, json=draft)).status_code == 403
    impact = (await client.post(preview, headers=ops, json=draft)).json()
    assert impact["affected_calls"] == impact["affected_customers"] == 1
    assert impact["original_micros"] == 5_000 and impact["projected_micros"] == 10_000
    excluded = draft | {"release": {"base": 1, "orgs": [str(uuid.uuid4())]}}
    outside = (await client.post(preview, headers=ops, json=excluded)).json()
    assert outside["examined"] == outside["affected_customers"] == outside["sampled_windows"] == 0
    assert outside["oldest_sample"] is outside["newest_sample"] is None
    assert impact["sampled_windows"] == 1
    assert impact["oldest_sample"] == impact["newest_sample"]
    assert len((await client.get("/api/v1/price-books", headers=ops)).json()) == 1
    await _publish(client, ops, fin, _content())
    assert (await client.post(preview, headers=ops, json=draft)).status_code == 409
    missing = await client.get("/api/v1/price-books/2/points-replay", headers=fin)
    assert missing.json()["missing_price"] == 1


async def test_replay_window_coverage_uses_only_in_scope_untruncated_records(
    client: httpx.AsyncClient,
    ops: dict[str, str],
    fin: dict[str, str],
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = await _active_org(client, idp, sessionmaker, "window")
    await _publish(client, ops, fin, _content(1_000_000))
    now = datetime.now(UTC)
    async with sessionmaker.begin() as db:
        for i in range(-1, 31):
            db.add(
                UsageRecord(
                    settle_key=f"days-{i}",
                    call_id=f"days-{i}",
                    customer_org_id=org,
                    token_id="key",
                    model="chat",
                    channel_id="chan-a",
                    usage={"input_tokens": 1_000},
                    usage_source="real",
                    succeeded=True,
                    price_tier="standard",
                    price_version=1,
                    bill_micros=0,
                    occurred_at=now - timedelta(days=i, hours=3),
                )
            )
    endpoint = "/api/v1/price-books/1/points-replay"
    full = (await client.get(endpoint, headers=fin)).json()
    assert full["examined"] == full["sampled_windows"] == 30
    assert not full["limited"]
    assert datetime.fromisoformat(full["oldest_sample"]) == now - timedelta(days=29, hours=3)
    assert datetime.fromisoformat(full["newest_sample"]) == now - timedelta(hours=3)
    monkeypatch.setattr("portal_api.point_replay.SAMPLE_LIMIT", 2)
    partial = (await client.get(endpoint, headers=fin)).json()
    assert partial["limited"] and partial["examined"] == partial["sampled_windows"] == 2
    assert datetime.fromisoformat(partial["oldest_sample"]) == now - timedelta(days=1, hours=3)
