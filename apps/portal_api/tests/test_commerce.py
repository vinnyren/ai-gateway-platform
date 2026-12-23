"""客户提交与财务处理使用不同登录身份和真实 PostgreSQL。"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_credit_api import _consume, _org
from test_plans_api import _active_org
from test_price_book_api import _content, _publish

from gw_contracts import point_store
from gw_domain.point_wallet import WalletError
from gw_domain.statements import Period
from portal_api import credit, ledger


async def test_monthly_invoice_reconciles_red_receipt_and_prevents_duplicate(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _org(client, idp, sessionmaker, "alice", 50000000)
    await _consume(sessionmaker, org, 12500007)
    period = Period.of(credit.today_bj())
    await credit.issue_statements(sessionmaker, period, period.end + timedelta(hours=1))
    own = idp.customer_headers("alice")
    other = idp.customer_headers("bob")
    fin = idp.headers("finance", ["finance"])
    [bill] = (await client.get(f"/api/v1/customer-orgs/{org}/statements", headers=own)).json()
    data = {"request_id": str(uuid.uuid4()), "title": "示例公司", "statement_id": bill["id"]}
    url = f"/api/v1/customer-orgs/{org}/invoices"
    assert (await client.post(url, headers=other, json=data)).status_code == 403
    invoices = await asyncio.gather(
        *(
            client.post(url, headers=own, json={**data, "request_id": str(uuid.uuid4())})
            for _ in range(2)
        )
    )
    assert sorted(r.status_code for r in invoices) == [200, 409]
    item = next(i.json() for i in invoices if i.status_code == 200)
    ref = f"{url}/{item}"
    issue = {"action": "issue", "reference": "ORIGINAL", "note": "已核对"}
    assert (await client.post(ref, headers=own, json=issue)).status_code == 403
    assert (await client.post(ref, headers=fin, json=issue)).status_code == 200
    assert (await client.post(ref, headers=fin, json=issue)).status_code == 409
    query = f"/api/v1/commerce?org_id={org}"
    [issued] = (await client.get(query, headers=own)).json()["invoices"]
    assert issued["micros"] == issued["net_micros"] == 12500000
    assert (
        await client.post(ref, headers=own, json={"action": "reverse_request", "note": "抬头错误"})
    ).status_code == 200
    assert (
        await client.post(ref, headers=fin, json={**issue, "action": "reverse"})
    ).status_code == 409
    red = {"action": "reverse", "reference": "RED", "note": "完成红冲"}
    assert (await client.post(ref, headers=fin, json=red)).status_code == 200
    [reversed_] = (await client.get(query, headers=own)).json()["invoices"]
    assert reversed_["net_micros"] == 0 and reversed_["red_receipt"] == "RED"
    assert reversed_["statement_id"] == bill["id"]
    from io import BytesIO

    import openpyxl

    from portal_api.api.digest_routes import deliver

    base = f"/api/v1/customer-orgs/{org}"
    await client.put(base + "/billing-digest", headers=own, json={"frequency": "monthly"})
    await deliver(sessionmaker, period.end + timedelta(hours=5))
    async with sessionmaker() as db:
        assert (
            await db.scalar(
                text(
                    "SELECT count(*) FROM customer_notification WHERE kind='billing_digest' "
                    "AND body LIKE :term"
                ),
                {"term": "%" + bill["id"] + "%"},
            )
            == 1
        )
    change = {
        "account": "gifted",
        "delta_micros": 45000,
        "memo": "争议补偿",
        "reason": "内部复核",
        "statement_id": bill["id"],
        "statement_revision": 1,
    }
    path = base + "/ledger-adjustments"
    assert (
        await client.post(path, json=change | {"statement_id": str(uuid.uuid4())}, headers=fin)
    ).status_code == 404
    req = await client.post(path, json=change, headers=fin)
    assert req.status_code == 201, req.text
    url2 = f"/api/v1/approvals/{req.json()['id']}/approve"
    assert (await client.post(url2, json={}, headers=fin)).status_code == 403
    approved = await client.post(url2, json={}, headers=idp.headers("checker", ["platform_admin"]))
    assert approved.status_code == 200, approved.text
    assert (await client.post(path, json=change, headers=fin)).status_code == 409
    [changed] = (await client.get(base + "/statements", headers=own)).json()
    assert changed["revision"] == 2 and changed["gift_adjustment"] == 45000
    assert changed["amount_due_micros"] == bill["amount_due_micros"]
    file = await client.get(f"/api/v1/statements/{bill['id']}/export", headers=own)
    workbook = openpyxl.load_workbook(BytesIO(file.content))
    assert workbook["修订差异"]["D2"].value == 0.045
    assert workbook["修订差异"]["F2"].value == "争议补偿"
    assert "内部复核" not in str(list(workbook["修订差异"].values))
    assert (await client.post(url, headers=own, json=data)).status_code == 200


async def test_ticket_assignment_sla_customer_isolation_and_checked_compensation(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _active_org(client, idp, sessionmaker, "alice")
    own = idp.customer_headers("alice")
    fin = idp.headers("finance", ["finance"])
    checker = idp.headers("admin", ["platform_admin"])
    url = f"/api/v1/customer-orgs/{org}/tickets"
    data = {
        "request_id": str(uuid.uuid4()),
        "severity": "critical",
        "subject": "失败",
        "note": "待核查",
    }
    assert (
        await client.post(url, headers=own, json={**data, "call_id": "absent"})
    ).status_code == 404
    for _ in range(2):
        result = await client.post(url, headers=own, json=data)
        assert result.status_code == 200, result.text
    ref = url + "/" + data["request_id"]
    await client.get("/api/v1/me", headers=fin)
    board = (await client.get("/api/v1/commerce", headers=fin)).json()
    assert board["can_handle"] and len(board["tickets"]) == 1
    assert (await client.get("/api/v1/commerce", headers=own)).status_code == 403
    assert (
        await client.get(f"/api/v1/commerce?org_id={org}", headers=idp.customer_headers("other"))
    ).status_code == 403
    async with sessionmaker.begin() as db:
        await db.execute(text("UPDATE support_ticket SET due_at=now()-interval '1 hour'"))
    assign = {"action": "assign", "assignee": board["operators"][0]["id"], "note": "已接单"}
    assert (await client.post(ref, headers=own, json=assign)).status_code == 403
    assert (await client.post(ref, headers=fin, json=assign)).status_code == 200
    compensate = {"action": "compensate", "micros": 500000, "note": "试运行赔付"}
    assert (await client.post(ref, headers=fin, json=compensate)).status_code == 200
    assert (await client.post(ref, headers=fin, json=compensate)).status_code == 409
    resolve = {"action": "resolve", "note": "已修复"}
    assert (await client.post(ref, headers=fin, json=resolve)).status_code == 409
    query = f"/api/v1/commerce?org_id={org}"
    [ticket] = (await client.get(query, headers=own)).json()["tickets"]
    assert ticket["overdue"] and ticket["compensation_status"] == "pending"
    decide = f"/api/v1/approvals/{ticket['approval_id']}/approve"
    assert (await client.post(decide, headers=fin, json={})).status_code == 403
    assert (await client.post(decide, headers=checker, json={})).status_code == 200
    assert (await client.post(ref, headers=fin, json=resolve)).status_code == 200
    assert (
        await client.post(ref, headers=own, json={"action": "close", "note": "确认"})
    ).status_code == 200
    [ticket] = (await client.get(query, headers=own)).json()["tickets"]
    assert ticket["status"] == "closed" and ticket["ledger_txn_id"] and len(ticket["messages"]) == 5
    async with sessionmaker() as db:
        assert (await ledger.balances(db, org)).gifted_micros == 500000


async def test_trial_upgrade_refund_and_replay(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _active_org(client, idp, sessionmaker, "alice")
    own = idp.customer_headers("alice")
    ops = idp.headers("ops", ["operations"])
    await _publish(client, ops, idp.headers("finance", ["finance"]), _content())
    shelf = "/api/v1/point-offers"
    data = {
        "name": "Coding Plan",
        "model": "chat",
        "unit": "requests",
        "quantity": 100,
        "price_micros": 30000000,
        "months": 1,
        "trial_days": 7,
        "trial_quantity": 1,
    }
    assert (await client.post(shelf, headers=own, json=data)).status_code == 403
    sku = (await client.post(shelf, headers=ops, json=data)).json()
    command: dict[str, Any] = {
        "request_id": str(uuid.uuid4()),
        "offer": sku,
        "version": 1,
        "action": "trial",
    }
    url = f"/api/v1/customer-orgs/{org}/point-subscriptions"
    trial = (await client.post(url, headers=own, json=command)).json()
    assert (await client.post(url, headers=own, json=command)).json() == trial
    # 试用用满仍可转正，不能用已终止的批次再次升级。
    consumed = await client.post(
        f"/api/v1/customer-orgs/{org}/point-wallet/orders",
        headers=idp.headers("fin", ["finance"]),
        json={
            "version": 1,
            "request_id": str(uuid.uuid4()),
            "kind": "trial",
            "model": "chat",
            "usage": {"input_tokens": 1000},
        },
    )
    assert consumed.status_code == 200, consumed.text
    assert consumed.json()["batches"][0]["remaining"] == 0
    from sqlalchemy.ext.asyncio import AsyncEngine

    from portal_api import point_maintenance

    async with sessionmaker() as db:
        engine = db.bind
        assert isinstance(engine, AsyncEngine)
        for _ in range(2):
            assert await point_maintenance.run(engine, datetime.now(UTC)) == 0
        reminder = await db.scalar(
            text("""
            SELECT body FROM customer_notification WHERE kind='point_plan_expiring'
        """)
        )
        assert reminder and "Coding Plan" in reminder and "转为正式订阅" in reminder
    stats = (await client.get(shelf, headers=ops)).json()["metrics"]
    assert len(stats) == 1 and stats[0]["due"] == 1 and stats[0]["trials"] == 1
    assert (await client.get(shelf, params={"org_id": str(org)}, headers=own)).json()[
        "metrics"
    ] == []
    dup = {**command, "request_id": str(uuid.uuid4())}
    assert (await client.post(url, headers=own, json=dup)).status_code == 409
    upgrade = {**dup, "action": "upgrade", "previous": trial}
    result = await client.post(url, headers=own, json=upgrade)
    assert result.status_code == 200, result.text
    summary = (await client.get(f"{shelf}?org_id={org}", headers=own)).json()
    assert sum(s["remaining"] for s in summary["subscriptions"]) == 100
    assert (await client.post(f"{shelf}/{sku}/retire", headers=ops)).status_code == 200
    cancel = {
        **command,
        "action": "cancel",
        "previous": result.json(),
        "request_id": str(uuid.uuid4()),
    }
    assert (await client.post(url, headers=own, json=cancel)).status_code == 200
    # 退订和转正都已经终止原批次。
    async with sessionmaker() as db:
        for key in (trial, result.json()):
            with pytest.raises(WalletError, match="原订阅已结束"):
                await point_store.order(
                    db,
                    org,
                    str(uuid.uuid4()),
                    point_store.Order("upgrade", 1, 100, "requests", 50_000_000, batch=key),
                    datetime.now(UTC),
                )
    [summary_row] = (await client.get(shelf, headers=ops)).json()["metrics"]
    assert summary_row["due"] == summary_row["active"] == summary_row["net_micros"] == 0
    assert summary_row["upgrades"] == summary_row["cancellations"] == 1
    async with sessionmaker() as db:
        report = await point_store.reconcile(db, org, datetime.now(UTC))
        assert not report.discrepancies and report.funds_micros == 0
        assert await db.scalar(text("SELECT count(*) FROM ledger_txn")) == 0


async def test_exports_digest_timeout_and_cross_org_isolation(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from portal_api.api.digest_routes import deliver

    org = await _org(client, idp, sessionmaker, "alice", 50000000)
    own = idp.customer_headers("alice")
    other = idp.customer_headers("bob")
    await _consume(sessionmaker, org, 12500007)
    period = Period.of(credit.today_bj())
    await credit.issue_statements(sessionmaker, period, period.end + timedelta(hours=1))
    [bill] = (await client.get(f"/api/v1/customer-orgs/{org}/statements", headers=own)).json()
    base = f"/api/v1/customer-orgs/{org}/billing-digest"
    assert (await client.put(base, headers=other, json={"frequency": "daily"})).status_code == 403
    assert (await client.put(base, headers=own, json={"frequency": "daily"})).status_code == 200
    args = {"statement_id": bill["id"], "request_id": str(uuid.uuid4())}
    for _ in range(2):
        queued = await client.post(base + "/exports", headers=own, json=args)
        assert queued.status_code == 202, queued.text
    path = base + "/exports/" + args["request_id"]
    assert (await client.get(path, headers=other)).status_code == 403
    assert (await client.get(path, headers=own)).content.startswith(b"PK")
    result = (await client.get(base, headers=own)).json()
    assert len(result["jobs"]) == 1 and result["jobs"][0]["ready_at"]
    assert [r["days"] for r in result["estimates"]] == [7, 30]
    now = datetime.now(UTC) + timedelta(days=1)
    for _ in range(2):
        await deliver(sessionmaker, now)
    async with sessionmaker.begin() as db:
        assert (
            await db.scalar(
                text("SELECT count(*) FROM customer_notification WHERE kind='billing_digest'")
            )
            == 1
        )
        assert (
            await db.scalar(
                text("SELECT count(*) FROM customer_notification WHERE kind='export_ready'")
            )
            == 1
        )
        await db.execute(text("UPDATE billing_export SET expires_at=now()-interval '1 second'"))
    assert (await client.get(path, headers=own)).status_code == 404


async def test_usage_forecast_full_days_reset_and_budget_boundary(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    from portal_api.api.digest_routes import outlook
    from portal_api.models import CustomerBudgetVersion, UsageRecord

    org = await _active_org(client, idp, sessionmaker, "forecast")
    now = datetime(2026, 12, 10, 4, tzinfo=UTC)
    async with sessionmaker.begin() as db:
        db.add(
            CustomerBudgetVersion(
                customer_org_id=org,
                subject_id=org,
                version=1,
                period="monthly",
                cap_micros=900,
                webhook=False,
                operation_id=uuid.uuid4(),
                effective_at=now - timedelta(days=30),
                reset_at=now - timedelta(days=2),
            )
        )
        for day, amount in [(10, 800), (7, 200), (1, 500), (0, 100)]:
            at = now - timedelta(days=day, minutes=1)
            db.add(
                UsageRecord(
                    settle_key=f"day{day}",
                    call_id=str(day),
                    customer_org_id=org,
                    token_id="t",
                    model="chat",
                    channel_id="channel",
                    usage={},
                    usage_source="real",
                    succeeded=True,
                    price_tier="standard",
                    bill_micros=amount,
                    occurred_at=at,
                    budget_at=at,
                )
            )
        await db.flush()
        cap, used, reset, projections = await outlook(db, org, now)
        assert cap == 900 and used == 600 and reset and reset.date().month == 1
        assert [p.actual_micros for p in projections] == [700, 1500]
        assert projections[0].projected_end == now + timedelta(days=3)
        assert projections[1].projected_end == now + timedelta(days=6)


async def test_digest_thresholds_and_email_retry(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from gw_domain.plans import BILLING_TZ
    from portal_api.api.digest_routes import deliver
    from portal_api.models import UsageRecord

    org = uuid.UUID(await _org(client, idp, sessionmaker, "digest", 50000000))
    own = idp.customer_headers("digest")
    url = f"/api/v1/customer-orgs/{org}/billing-digest"
    invalid = await client.put(url, headers=own, json={"frequency": "none", "thresholds": [90, 70]})
    assert invalid.status_code == 422
    pref = {"frequency": "daily", "by_email": True, "by_webhook": True, "thresholds": [70, 85, 95]}
    assert (await client.put(url, headers=own, json=pref)).json() == pref
    now = datetime.now(BILLING_TZ).replace(hour=12, minute=0) + timedelta(days=1)
    async with sessionmaker.begin() as db:
        await db.execute(
            text("""
            INSERT INTO customer_budget_version(customer_org_id,subject_id,version,
              period,cap_micros,webhook,effective_at,operation_id)
            VALUES(:org,:org,1,'daily',10000,false,now(),gen_random_uuid())
        """),
            {"org": org},
        )
        db.add(
            UsageRecord(
                settle_key="digest-points",
                call_id="bill",
                customer_org_id=org,
                token_id="key",
                model="doc",
                channel_id="summary",
                usage={},
                usage_source="real",
                succeeded=True,
                price_tier="standard",
                bill_micros=0,
                point_quote={"wallet": True, "sale_micros": 8600},
                occurred_at=now - timedelta(minutes=10),
                budget_at=now - timedelta(minutes=10),
            )
        )
    await asyncio.gather(deliver(sessionmaker, now), deliver(sessionmaker, now))
    await deliver(sessionmaker, now)
    rows = (await client.get(url, headers=own)).json()["deliveries"]
    assert len(rows) == 3 and {r["title"] for r in rows} == {
        "用量账单订阅",
        "组织预算用量已达到 70%",
        "组织预算用量已达到 85%",
    }
    assert all(r["webhook"] == r["email"] == "pending" for r in rows)
    assert (await client.get(url, headers=idp.customer_headers("other"))).status_code == 403


async def test_digest_outbox_sends_and_records_acknowledgement(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from unittest.mock import AsyncMock, patch

    from gw_contracts import digest, valkey
    from portal_api import billing_delivery

    org = uuid.UUID(await _org(client, idp, sessionmaker, "signed", 50000000))
    now = datetime.now(UTC)
    async with sessionmaker.begin() as session:
        await billing_delivery.enqueue(
            session, org, now, "billing_digest", "周一", 300, None, None, False, True
        )
    fake = AsyncMock()
    fake.get.return_value = None
    fake.__aenter__.return_value = fake
    with patch.object(valkey, "connect", return_value=fake):
        await billing_delivery.publish(sessionmaker, "memory", now)
        payload = next(iter(fake.zadd.call_args.args[1]))
        assert digest.DigestEvent.model_validate_json(payload).org == org
        fake.get.return_value = digest.DigestResult(
            status="delivered", http_status=204
        ).model_dump_json()
        await billing_delivery.publish(sessionmaker, "memory", now)
    async with sessionmaker() as session:
        assert await session.scalar(text("SELECT status FROM billing_delivery")) == "delivered"


async def test_balance_offer_atomic_replay_refund_and_no_sandbox_conversion(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gw_contracts import ledger_store
    from gw_domain.ledger import Account, top_up
    from portal_api.api import offer_routes

    org = await _active_org(client, idp, sessionmaker, "buyer")
    own = idp.customer_headers("buyer")
    ops = idp.headers("ops", ["operations"])
    await _publish(client, ops, idp.headers("finance", ["finance"]), _content())
    shelf = "/api/v1/point-offers"
    data = dict(
        name="sandbox",
        model="chat",
        unit="requests",
        quantity=9,
        price_micros=3000000,
        months=1,
        trial_days=0,
        trial_quantity=0,
    )
    legacy = (await client.post(shelf, headers=ops, json=data)).json()
    monkeypatch.setattr(offer_routes, "_enabled", lambda request: False)
    assert (await client.post(shelf, headers=ops, json=data)).status_code == 403
    sku = (
        await client.post(shelf, headers=ops, json={**data, "name": "paid", "funded": True})
    ).json()
    assert [s["id"] for s in (await client.get(shelf, headers=ops)).json()["offers"]] == [sku]
    url = f"/api/v1/customer-orgs/{org}/point-subscriptions"
    buy = dict(
        request_id=str(uuid.uuid4()), offer=sku, version=1, action="purchase", use_balance=True
    )
    assert (await client.post(url, headers=own, json={**buy, "offer": legacy})).status_code == 409
    assert (await client.post(url, headers=own, json=buy)).status_code == 402
    async with sessionmaker() as db:
        assert not await point_store.batches(db, org)
        await ledger_store.post(
            db,
            top_up(org, 5000000, Account.CLEARING_BANK_TRANSFER),
            kind="top_up",
            actor="finance",
            customer_org_id=org,
            idempotency_key="posted",
        )
        await db.commit()
    a, b = await asyncio.gather(*(client.post(url, headers=own, json=buy) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    sub = (await client.get(f"{shelf}?org_id={org}", headers=own)).json()["subscriptions"][0]
    assert sub["key"] == a.json() and sub["ledger_txn_id"] and sub["funded"]
    async with sessionmaker() as db:
        assert (await ledger.balances(db, org)).paid_micros == 2000000
    cancel = {**buy, "action": "cancel", "previous": a.json(), "request_id": str(uuid.uuid4())}
    for _ in range(2):
        assert (await client.post(url, headers=own, json=cancel)).status_code == 200
    async with sessionmaker() as db:
        assert (await ledger.balances(db, org)).paid_micros == 5000000
        assert await db.scalar(text("SELECT count(ledger_txn_id) FROM point_payment")) == 2
        check = await point_store.reconcile(db, org, datetime.now(UTC))
        assert not check.discrepancies and check.funds_micros == 0
    summary = (
        await client.get(
            "/api/v1/partners/business", headers=idp.headers("fin-report", ["finance"])
        )
    ).json()
    assert summary["point_debit_micros"] == summary["point_return_micros"] == 3000000
    refill = url.removesuffix("point-subscriptions") + "point-wallet/refill"
    rule = dict(
        version=1, enabled=True, threshold=10000, amount=100, daily=100, revision=0, funded=True
    )
    paid = await client.put(refill, headers=own, json=rule)
    assert paid.status_code == 200 and "实付余额补充" in paid.json()["outcome"], paid.text
    assert (
        "已达当日"
        in (await client.put(refill, headers=own, json={**rule, "revision": 1})).json()["outcome"]
    )
    async with sessionmaker() as db:
        check = await point_store.reconcile(db, org, datetime.now(UTC))
        assert not check.discrepancies and check.funds_micros > 0
        assert (await ledger.balances(db, org)).paid_micros == 5000000 - check.funds_micros
        await db.execute(text("DELETE FROM point_payment WHERE key LIKE 'wallet-refill:%'"))
        assert (await point_store.reconcile(db, org, datetime.now(UTC))).discrepancies


async def test_product_scope_controls_marketplace_keys_and_package_orders(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org = await _active_org(client, idp, sessionmaker, "scope-owner")
    other = await _active_org(client, idp, sessionmaker, "other-owner")
    customer = idp.customer_headers("scope-owner")
    admin = idp.headers("admin", ["platform_admin"])
    ops = idp.headers("ops", ["operations"])
    book = _content()
    book["models"]["rank"] = book["models"]["chat"]
    await _publish(client, ops, idp.headers("finance", ["finance"]), book)
    async with sessionmaker.begin() as session:
        await session.execute(
            text("INSERT INTO catalog_release(model,legacy) VALUES ('chat',true),('rank',true)")
        )
    root = f"/api/v1/customer-management/{org}"
    base = f"/api/v1/customer-orgs/{org}"
    url = f"{root}/products/{org}"
    shelf = "/api/v1/point-offers"
    offer = await client.post(
        shelf,
        headers=ops,
        json={
            "name": "共享双模型包",
            "model": "chat",
            "models": ["chat", "rank"],
            "unit": "points",
            "quantity": 300,
            "price_micros": 30000,
            "months": 1,
            "trial_days": 1,
            "trial_quantity": 100,
        },
    )
    assert offer.is_success, offer.text
    view = (await client.get(root, headers=admin)).json()
    assert view["packs"] == [{"name": "共享双模型包", "models": ["chat", "rank"]}]
    member = view["members"][0]["id"]
    scope = {"models": ["chat"], "expected_version": 0, "note": "指定产品"}
    for role in (customer, ops):
        assert (await client.put(url, headers=role, json=scope)).status_code == 403
    foreign = f"/api/v1/customer-management/{other}/products/{member}"
    assert (await client.put(foreign, headers=admin, json=scope)).status_code == 404
    for invalid in (["*"], ["exp/secret"], ["unknown"], ["chat", "chat"]):
        r = await client.put(url, headers=admin, json={**scope, "models": invalid})
        assert r.status_code == 422
    assert (await client.put(url, headers=admin, json=scope)).is_success
    assert (await client.put(url, headers=admin, json=scope)).status_code == 409
    market = await client.get(base + "/marketplace", headers=customer)
    assert [m["model"] for m in market.json()["models"]] == ["chat"]
    order = {
        "request_id": str(uuid.uuid4()),
        "version": 1,
        "offer": offer.json(),
        "action": "trial",
    }
    subscribe = base + "/point-subscriptions"
    assert (await client.post(subscribe, headers=customer, json=order)).status_code == 403
    offers = (await client.get(shelf, params={"org_id": str(org)}, headers=customer)).json()
    assert not offers["offers"][0]["authorized"] and not offers["subscriptions"]
    assert (
        await client.post(
            base + "/tokens", headers=customer, json={"alias": "forbidden", "models": ["rank"]}
        )
    ).status_code == 403
    assert (
        await client.put(
            url, headers=admin, json={**scope, "expected_version": 1, "models": ["chat", "rank"]}
        )
    ).is_success
    trial = await client.post(subscribe, headers=customer, json=order)
    assert trial.is_success, trial.text
    assert (
        await client.put(f"{root}/products/{member}", headers=admin, json={**scope, "models": []})
    ).is_success
    assert not (await client.get(base + "/marketplace", headers=customer)).json()["models"]
    assert (
        await client.post(base + "/tokens", headers=customer, json={"alias": "inherit"})
    ).status_code == 403
    assert (
        await client.put(url, headers=admin, json={**scope, "expected_version": 2, "models": []})
    ).is_success
    assert (await client.post(subscribe, headers=customer, json=order)).json() == trial.json()
    cancel = {
        **order,
        "action": "cancel",
        "request_id": str(uuid.uuid4()),
        "previous": trial.json(),
    }
    r = await client.post(subscribe, headers=customer, json=cancel)
    assert r.is_success, r.text


async def test_actual_wallet_debits_do_not_duplicate_multi_batch_usage(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from zoneinfo import ZoneInfo

    from gw_domain.points import PointPolicy
    from portal_api.models import ApiToken, UsageRecord

    org = await _active_org(client, idp, sessionmaker, "wallet-owner")
    owner = idp.customer_headers("wallet-owner")
    finance = idp.headers("finance", ["finance"])
    await _publish(client, idp.headers("ops", ["operations"]), finance, _content())
    member = (await client.get("/api/v1/me", headers=owner)).json()["member"]["id"]
    now = datetime.now(UTC)
    token = uuid.uuid4()
    async with sessionmaker.begin() as session:
        session.add(
            ApiToken(
                id=token,
                customer_org_id=org,
                member_id=uuid.UUID(member),
                alias="points",
                models=[],
            )
        )
        await point_store.order(session, org, "gift", point_store.Order("gift", 1, 30), now)
        await point_store.order(session, org, "paid", point_store.Order("paid", 1, 70), now)
        for i in range(2):
            if i:
                await point_store.order(
                    session, org, "pack", point_store.Order("plan", 1, 1, unit="requests"), now
                )
            key = f"usage:key{i}"
            quote = PointPolicy.parse({}).convert(10000)
            await point_store.consume(
                session,
                org,
                key,
                1,
                quote,
                "chat",
                5,
                now,
                usage={"input_tokens": 5},
                group="standard",
                channel="chan-a",
                succeeded=True,
            )
            session.add(
                UsageRecord(
                    settle_key=key,
                    call_id=key,
                    customer_org_id=org,
                    token_id=str(token),
                    model="chat",
                    channel_id="chan-a",
                    usage={"input_tokens": 5},
                    usage_source="real",
                    succeeded=True,
                    price_version=1,
                    price_tier="standard",
                    point_quote={"wallet": True, "sale_micros": 10000, "charged": "1.00"},
                    bill_micros=0,
                    cost_micros=2000,
                    occurred_at=now,
                )
            )
    records = (await client.get(f"/api/v1/customer-orgs/{org}/usage-records", headers=owner)).json()
    assert [r["wallet_debit"] for r in records] == [
        {"points": "0.00", "requests": 1, "tokens": 0},
        {"points": "1.00", "requests": 0, "tokens": 0},
    ]
    month = now.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")
    result = await client.get(
        f"/api/v1/customer-management/{org}/usage",
        headers=finance,
        params={"month": month, "mode": "points"},
    )
    assert result.is_success, result.text
    (row,) = result.json()
    assert row["calls"] == 2 and row["budget_micros"] == 20000 and row["cost_micros"] == 4000
    assert row["debited_points"] == "1.00" and row["debited_requests"] == 1
