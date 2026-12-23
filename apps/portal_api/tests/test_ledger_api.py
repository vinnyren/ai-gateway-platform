"""账本：调账审批与余额读取、消费扣减顺序与幂等、数据库兜底的不变式、自洽对账。"""

import uuid
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.ledger import Account, gift, top_up
from portal_api import ledger, maintenance
from portal_api.models import BillingMode, CustomerOrg, LedgerTxnKind
from portal_api.settings import Settings


async def _signup(client: httpx.AsyncClient, idp: FakeIdP, sub: str) -> str:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub),
    )
    assert r.status_code == 201, r.text
    org_id: str = r.json()["id"]
    return org_id


async def _adjust(
    client: httpx.AsyncClient,
    org_id: str,
    maker: dict[str, str],
    checker: dict[str, str],
    **body: Any,
) -> httpx.Response:
    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/ledger-adjustments",
        json={"memo": "开户赠送", "reason": "活动", **body},
        headers=maker,
    )
    assert r.status_code == 201, r.text
    return await client.post(
        f"/api/v1/approvals/{r.json()['id']}/approve", json={}, headers=checker
    )


async def _org(sessionmaker: async_sessionmaker[AsyncSession], credit: int = 0) -> CustomerOrg:
    async with sessionmaker() as session, session.begin():
        org = CustomerOrg(
            name="测试",
            billing_mode=BillingMode.POSTPAID if credit else BillingMode.PREPAID,
            credit_limit_micros=credit,
        )
        session.add(org)
    return org


async def test_adjustment_maker_checker_and_reads(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    fin = idp.headers("fin-1", ["finance"])
    fin2 = idp.headers("fin-2", ["finance"])
    admin = idp.headers("adm-1", ["platform_admin"])
    ops = idp.headers("ops-1", ["operations"])
    org_id = await _signup(client, idp, "alice")
    other_org = await _signup(client, idp, "bob")

    # 发起人不能复核；运营不能发起调账
    r = await _adjust(client, org_id, fin, fin, account="paid", delta_micros=100_000_000)
    assert r.status_code == 403, r.text
    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/ledger-adjustments",
        json={"account": "paid", "delta_micros": 1, "memo": "x", "reason": "x"},
        headers=ops,
    )
    assert r.status_code == 403
    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/ledger-adjustments",
        json={"account": "receivable", "delta_micros": 1, "memo": "x", "reason": "x"},
        headers=fin,
    )
    assert r.status_code == 422

    # 上面那张待审单由另一人批准；再调一笔赠送余额
    pending = (await client.get("/api/v1/approvals?status=pending", headers=admin)).json()
    assert [a["type"] for a in pending] == ["ledger_adjust"]
    r = await client.post(f"/api/v1/approvals/{pending[0]['id']}/approve", json={}, headers=admin)
    assert r.status_code == 200 and r.json()["status"] == "applied", r.text
    r = await _adjust(client, org_id, fin, fin2, account="gifted", delta_micros=30_000_000)
    assert r.status_code == 200, r.text

    balance = (await client.get(f"/api/v1/customer-orgs/{org_id}/balance", headers=ops)).json()
    assert balance == {
        "paid_micros": 100_000_000,
        "gifted_micros": 30_000_000,
        "receivable_micros": 0,
        "refunding_micros": 0,
        "credit_limit_micros": 0,
        "available_micros": 130_000_000,
    }
    # 客户组织管理员能看自己组织的余额与分录，看不到别的组织
    alice = idp.customer_headers("alice")
    messages = (
        await client.get(f"/api/v1/customer-orgs/{org_id}/notifications", headers=alice)
    ).json()
    changes = [v["body"] for v in messages["items"] if v["kind"] == "ledger_adjusted"]
    assert len(changes) == 2 and "+30.000000" in changes[0] and "+100.000000" in changes[1]
    assert "开户赠送" not in "".join(changes)
    r = await client.get(f"/api/v1/customer-orgs/{org_id}/ledger", headers=alice)
    assert r.status_code == 200
    entries = r.json()
    assert [(e["kind"], e["account"], e["delta_micros"], e["memo"]) for e in entries] == [
        ("adjustment", "gifted", 30_000_000, "开户赠送"),
        ("adjustment", "paid", 100_000_000, "开户赠送"),
    ]
    r = await client.get(
        f"/api/v1/customer-orgs/{org_id}/ledger?before={entries[0]['entry_id']}", headers=alice
    )
    assert [e["account"] for e in r.json()] == ["paid"]
    assert (
        await client.get(
            f"/api/v1/customer-orgs/{org_id}/balance", headers=idp.customer_headers("bob")
        )
    ).status_code == 403
    assert (
        await client.get(f"/api/v1/customer-orgs/{other_org}/balance", headers=alice)
    ).status_code == 403

    # 调账入审计，审批单记下调账前后余额
    approvals = (await client.get("/api/v1/approvals?status=applied", headers=admin)).json()
    assert {a["type"] for a in approvals} == {"ledger_adjust"}

    # 扣减到负数也照常记账（错账冲正），余额可为负
    r = await _adjust(client, org_id, fin, admin, account="paid", delta_micros=-150_000_000)
    assert r.status_code == 200, r.text
    balance = (await client.get(f"/api/v1/customer-orgs/{org_id}/balance", headers=ops)).json()
    assert (balance["paid_micros"], balance["available_micros"]) == (-50_000_000, -20_000_000)


async def test_consumption_order_and_idempotency(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _org(sessionmaker)
    async with sessionmaker() as session, session.begin():
        await ledger.post(
            session,
            top_up(org.id, 100, Account.CLEARING_ALIPAY),
            kind=LedgerTxnKind.TOP_UP,
            idempotency_key="payment:1",
            actor="test",
            customer_org_id=org.id,
        )
        await ledger.post(
            session,
            gift(org.id, 30),
            kind=LedgerTxnKind.GIFT,
            idempotency_key="gift:1",
            actor="test",
            customer_org_id=org.id,
        )
    for _ in range(2):  # 同一调用重复结算只入账一次
        async with sessionmaker() as session, session.begin():
            org_row = await session.get(CustomerOrg, org.id)
            assert org_row is not None
            posted = await ledger.consume(
                session, org_row, 150, idempotency_key="usage:call-1", actor="worker"
            )
    assert posted.created is False
    async with sessionmaker() as session:
        current = await ledger.balances(session, org.id)
        # 赠送 30 先扣完，实付 100 扣完，预付费没有授信，剩下 20 记为负余额
        assert (current.gifted_micros, current.paid_micros, current.receivable_micros) == (
            0,
            -20,
            0,
        )
        check = await ledger.reconcile(session)
        assert check.ok and check.txns == 3


async def test_postpaid_consumption_uses_credit(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _org(sessionmaker, credit=100)
    async with sessionmaker() as session, session.begin():
        org_row = await session.get(CustomerOrg, org.id)
        assert org_row is not None
        await ledger.consume(session, org_row, 130, idempotency_key="usage:c", actor="worker")
    async with sessionmaker() as session:
        current = await ledger.balances(session, org.id)
        assert (current.paid_micros, current.receivable_micros) == (0, 130)
        assert current.available(100) == -30


async def test_database_enforces_ledger_invariants(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _org(sessionmaker)
    async with sessionmaker() as session, session.begin():
        await ledger.post(
            session,
            gift(org.id, 30),
            kind=LedgerTxnKind.GIFT,
            idempotency_key="gift:1",
            actor="test",
            customer_org_id=org.id,
        )
    async with sessionmaker() as session:
        account_id = await session.scalar(
            text("SELECT id FROM ledger_account WHERE code = 'marketing_expense'")
        )

    async def insert_txn(session: AsyncSession, amounts: list[int]) -> None:
        txn_id = uuid.uuid4()
        await session.execute(
            text(
                "INSERT INTO ledger_txn (id, kind, idempotency_key, actor, memo)"
                " VALUES (:id, 'adjustment', :key, 'x', '')"
            ),
            {"id": txn_id, "key": str(txn_id)},
        )
        for amount in amounts:
            await session.execute(
                text("""
                    INSERT INTO ledger_entry (txn_id, account_id, amount_micros)
                    VALUES (:t, :a, :m)
                """),
                {"t": txn_id, "a": account_id, "m": amount},
            )

    # 借贷不平衡、没有分录、只有一条分录：提交时被拒
    for amounts in ([5, -4], [], [5]):
        with pytest.raises(DBAPIError, match="unbalanced"):
            async with sessionmaker() as session, session.begin():
                await insert_txn(session, amounts)
    # 只增不改；余额缓存不能直接改
    for sql in (
        "UPDATE ledger_entry SET amount_micros = 1",
        "DELETE FROM ledger_txn",
        "UPDATE ledger_account SET balance_micros = 0",
        "DELETE FROM ledger_account",
    ):
        with pytest.raises(DBAPIError, match=r"append-only|only through ledger entries"):
            async with sessionmaker() as session, session.begin():
                await session.execute(text(sql))
    async with sessionmaker() as session:
        assert (await ledger.reconcile(session)).ok


async def test_reconcile_reports_tampering(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org = await _org(sessionmaker)
    async with sessionmaker() as session, session.begin():
        await ledger.post(
            session,
            gift(org.id, 30),
            kind=LedgerTxnKind.GIFT,
            idempotency_key="gift:1",
            actor="test",
            customer_org_id=org.id,
        )
    # 绕过触发器（只有超级用户能做到）改余额缓存，对账必须发现
    async with sessionmaker() as session, session.begin():
        await session.execute(text("SET LOCAL session_replication_role = replica"))
        await session.execute(
            text("""
                UPDATE ledger_account SET balance_micros = balance_micros - 1
                WHERE code = 'org_gifted'
            """)
        )
    async with sessionmaker() as session:
        check = await ledger.reconcile(session)
    assert not check.ok
    assert [(cached, actual) for _, cached, actual in check.drifted_accounts] == [(-31, -30)]
    assert check.total_micros == -1 and check.unbalanced_txns == []


async def test_reconcile_ledger_task_exit_code(
    database_url: str, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    settings = Settings(database_url=database_url)
    assert await maintenance.reconcile_ledger(settings) == 0  # 空账本也是零差异
    org = await _org(sessionmaker)
    async with sessionmaker() as session, session.begin():
        await ledger.post(
            session,
            gift(org.id, 30),
            kind=LedgerTxnKind.GIFT,
            idempotency_key="gift:1",
            actor="test",
            customer_org_id=org.id,
        )
    assert await maintenance.reconcile_ledger(settings) == 0
    async with sessionmaker() as session, session.begin():
        await session.execute(text("SET LOCAL session_replication_role = replica"))
        await session.execute(text("UPDATE ledger_account SET balance_micros = 0"))
    assert await maintenance.reconcile_ledger(settings) == 1


async def test_daily_reconciliation_no_netting_and_scoping(
    sessionmaker: async_sessionmaker[AsyncSession], client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    from datetime import datetime

    from gw_contracts import ledger_store
    from gw_domain.plans import BILLING_TZ
    from portal_api.models import UsageRecord

    now = datetime.now(BILLING_TZ)
    org = await _org(sessionmaker, credit=100000)
    async with sessionmaker.begin() as session:
        for key, billed, posted in (
            ("under", 90, 100),
            ("over", 110, 100),
            ("missing", 50, 0),
            ("orphan", 0, 50),
        ):
            txn = (
                await ledger_store.consume(
                    session, org.id, 100000, posted, idempotency_key=key, actor="seed"
                )
                if posted
                else None
            )
            if billed:
                session.add(
                    UsageRecord(
                        settle_key=key,
                        call_id="=SUM(1)",
                        customer_org_id=org.id,
                        token_id="id",
                        model="chat",
                        channel_id="demo",
                        usage={},
                        usage_source="reported",
                        succeeded=True,
                        price_tier="standard",
                        bill_micros=billed,
                        occurred_at=now,
                        ledger_txn_id=txn.txn_id if txn else None,
                    )
                )
    endpoint = "/api/v1/daily-closing"
    read = idp.headers("f", ["finance"])
    params = {"day": now.date().isoformat()}
    assert (
        await client.get(endpoint, headers=idp.headers("unknown", []), params=params)
    ).status_code == 403
    assert (
        await client.get(endpoint, headers=read, params={"day": "2000-01-01"})
    ).status_code == 422
    res = await client.get(endpoint, headers=read, params=params)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["billed"] == data["posted"] == 250
    assert data["absolute_delta"] == 120 and data["exceptions"] == 4
    assert {x["result"] for x in data["rows"]} == {"金额不符", "缺入账", "缺计量"}
    csv = await client.get(endpoint + ".csv", headers=read, params=params)
    assert csv.status_code == 200 and "'=SUM(1)" in csv.text

    from datetime import timedelta

    from gw_domain.statements import Period
    from portal_api import closing, credit

    day = now.date()
    async with sessionmaker.begin() as session:
        assert await closing.recheck(session, day) == (0, 0)
        assert await closing.recheck(session, day + timedelta(days=1)) == (4, 120)
        assert await closing.recheck(session, day + timedelta(days=8)) == (4, 120)
        assert (
            await session.scalar(
                text("SELECT count(*) FROM support_ticket WHERE org=:org AND severity='high'"),
                {"org": org.id},
            )
            == 4
        )
        assert (
            await session.scalar(
                text("SELECT count(*) FROM support_ticket WHERE org=:org AND call_id IS NOT NULL"),
                {"org": org.id},
            )
            > 0
        )
        assert not await closing.blocked(session, org.id, day - timedelta(days=1))
        assert not await closing.blocked(session, uuid.uuid4(), day)
        assert (
            await credit._issue_one(session, org.id, Period.of(day).next)
            == "日对账差异未解除，暂停出账"
        )
    res = await client.get(endpoint, headers=read, params=params)
    assert res.json()["held_customers"] == [org.name]


async def test_closing_clears_only_after_match(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    from datetime import datetime, timedelta

    from gw_contracts import ledger_store
    from gw_domain.plans import BILLING_TZ
    from portal_api import closing
    from portal_api.models import UsageRecord

    now = datetime.now(BILLING_TZ)
    day = now.date() + timedelta(days=1)
    org = await _org(sessionmaker, credit=100000)
    async with sessionmaker.begin() as session:
        txn = await ledger_store.consume(
            session, org.id, 100000, 57, idempotency_key="late", actor="test"
        )
        assert await closing.recheck(session, day) == (1, 57)
        assert await closing.blocked(session, org.id, day)
        session.add(
            UsageRecord(
                settle_key="late",
                call_id="a",
                customer_org_id=org.id,
                token_id="id",
                model="chat",
                channel_id="demo",
                usage={},
                usage_source="reported",
                succeeded=True,
                price_tier="standard",
                bill_micros=57,
                occurred_at=now,
                ledger_txn_id=txn.txn_id,
            )
        )
        await session.flush()
        assert await closing.recheck(session, day) == (0, 0)
        assert not await closing.blocked(session, org.id, day)


async def test_supplier_overbilling_closes_with_distinct_correction(
    sessionmaker: async_sessionmaker[AsyncSession], client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    from datetime import datetime, timedelta

    from gw_contracts import ledger_store
    from gw_domain.plans import BILLING_TZ
    from portal_api import closing
    from portal_api.models import UsageRecord

    now = datetime.now(BILLING_TZ)
    previous = now - timedelta(days=28)
    org = await _org(sessionmaker, credit=100000)
    async with sessionmaker.begin() as db:
        txn = await ledger_store.consume(
            db, org.id, 100000, 1700, idempotency_key="supplier-ref", actor="test"
        )
        db.add(
            UsageRecord(
                settle_key="supplier-ref",
                call_id="original-request",
                customer_org_id=org.id,
                token_id="test",
                model="chat",
                channel_id="service",
                usage={},
                usage_source="reported",
                succeeded=True,
                price_tier="standard",
                bill_micros=1700,
                cost_micros=1200,
                occurred_at=previous,
                created_at=previous,
                ledger_txn_id=txn.txn_id,
            )
        )
    base = "/api/v1/daily-closing"
    endpoint = base + "/supplier"
    maker = idp.headers("maker", ["finance"])
    reviewer = idp.headers("reviewer", ["platform_admin"])
    data = {
        "day": previous.date().isoformat(),
        "channel": "service",
        "reference": "supplier-ref",
        "line": "L-09",
        "revision": 0,
        "micros": 1260,
    }
    for who in (reviewer, idp.customer_headers("maker"), idp.headers("audit", ["auditor"])):
        assert (await client.post(endpoint, json=data, headers=who)).status_code == 403
    for changes, code in (
        ({"channel": "other"}, 404),
        ({"day": str(now.date())}, 422),
        ({"micros": -1}, 422),
        ({"line": "=12"}, 422),
    ):
        assert (
            await client.post(endpoint, json={**data, **changes}, headers=maker)
        ).status_code == code
    for _ in range(2):
        res = await client.post(endpoint, json=data, headers=maker)
        assert res.status_code == 200, res.text
        assert res.json()["revision"] == 1 and res.json()["result"] == "上游多计"
        assert res.json()["call_id"] == "original-request"
        assert res.json()["billed"] == res.json()["posted"] == 1700
        assert res.json()["ticket_id"] == str(closing.case_id(org.id, "supplier-ref"))
    async with sessionmaker.begin() as db:
        assert await closing.blocked(db, org.id, now.date())
        assert await closing.recheck(db, now.date()) == (1, 60)
        assert (
            await db.scalar(
                text("SELECT count(*) FROM support_ticket WHERE call_id='original-request'")
            )
            == 1
        )
        record = await db.scalar(
            text("SELECT id FROM usage_record WHERE settle_key='supplier-ref'")
        )
    from portal_api import retention

    assert await retention._delete_batch(sessionmaker, [record], now) == 0
    correction = {**data, "line": "L-10", "micros": 1200, "revision": 1}
    for who, changes in ((maker, {}), (maker, {"revision": 0}), (reviewer, {"line": "L-09"})):
        assert (
            await client.post(endpoint, json={**correction, **changes}, headers=who)
        ).status_code == 409
    ok = await client.post(endpoint, json=correction, headers=reviewer)
    assert ok.status_code == 200, ok.text
    assert ok.json()["result"] == "正常" and ok.json()["revision"] == 2
    async with sessionmaker.begin() as db:
        assert not await closing.blocked(db, org.id, now.date())
        assert list(
            await db.scalars(text("SELECT amount FROM supplier_charge ORDER BY revision"))
        ) == [1260, 1200]
        assert (
            await db.scalar(text("SELECT count(*) FROM audit_log WHERE action='closing.supplier'"))
            == 2
        )
    report = (await client.get(base, headers=maker, params={"day": str(data["day"])})).json()
    assert report["absolute_delta"] == report["exceptions"] == 0
    assert report["rows"][0]["ticket_id"] == ok.json()["ticket_id"]
    assert report["rows"][0]["supplier_cost"] == 1200
    from portal_api import audit, business

    async with sessionmaker() as db:
        await business.register(
            db,
            audit.Actor("finance", "staff"),
            business.ExpenseInput(
                period=previous.strftime("%Y-%m"),
                revision=0,
                amount_micros=123,
                basis="calls",
                note="复核分摊",
            ),
        )
        board = await business.summary(
            db,
            previous - timedelta(seconds=1),
            previous + timedelta(seconds=1),
            previous - timedelta(days=31),
        )
        [row] = board.channels
        assert row.invoiced_calls == 1 and row.invoiced_micros == 1200 and not row.discrepancies
        assert row.verified_margin == 1700 - 1200 - 123
