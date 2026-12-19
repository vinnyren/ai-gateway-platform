"""用完整 PostgreSQL 迁移和本地 Valkey 验证点数结算与现金隔离。"""

import asyncio
import uuid
from datetime import timedelta

import pytest
import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from worker_billing import T0, _book, _event, _hold, _org, _paid, _publish_book, _records, _sync

from gw_contracts import point_store as store
from gw_contracts.billing_state import BillingState
from gw_contracts.point_store import Order
from gw_domain.point_wallet import WalletError
from portal_worker.settlement import Settler


async def test_fifo_concurrent_redelivery_and_no_double_billing(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    db = portal_db
    book = _book(1_000_000)
    book["models"]["chat"]["base_cost"].update(input=2_000_000, output=6_000_000)
    book["points"] = {
        "rules": [
            {"stage": "channel", "channel": "chan-1", "ppm": 900000},
            {"stage": "period", "start": 22, "end": 9, "ppm": 800000},
            {"stage": "group", "group": "standard", "ppm": 950000},
        ]
    }
    await _publish_book(db, 1, 1_000_000, T0, content=book)
    org = await _org(db, 25000)
    oid = uuid.UUID(org)
    async with db.begin() as c:
        for name, order in (
            ("cash", Order("paid", 1, 100)),
            ("long", Order("gift", 1, 10, days=20)),
            ("short", Order("gift", 1, 10, days=3)),
            ("expired", Order("gift", 1, 10, days=1)),
            ("p", Order("plan", 1, 2)),
            ("a", Order("addon", 1, 3)),
        ):
            assert await store.order(c, oid, name, order, T0)
            assert not await store.order(c, oid, name, order, T0)
    worker = Settler(db, valkey, trial_point_orgs=frozenset({oid}))
    event = _event(org, "not-in-cache")
    first, second = await asyncio.gather(worker.settle(event), worker.settle(event))
    assert first == second and first and first.bill_micros == 0
    assert await _paid(db, org) == 25000
    async with db.begin() as c:
        remaining = {b.id: b.remaining for b in await store.batches(c, oid)}
        assert remaining == {"p": 0, "a": 0, "short": 0, "long": 0, "cash": 91, "expired": 10}
        assert await store.expire(c, oid, T0 + timedelta(days=1)) == 1
        assert await store.expire(c, oid, T0 + timedelta(days=1)) == 0
        result = await store.reconcile(c, oid, T0 + timedelta(days=1), save=True)
        assert not result.discrepancies
        assert result.measured == 1 and result.residue == "0.002"
        assert result.funds_micros == 10000
    other = await _org(db, 25000)
    cash = await worker.settle(_event(other, "other"))
    assert cash and cash.bill_micros == 5000
    assert await _paid(db, other) == 20000


async def test_rate_change_preserves_basis_and_rejects_invalid_refunds(
    portal_db: AsyncEngine,
    valkey: "redis.Redis",
) -> None:
    db = portal_db
    org = await _org(db, 10000)
    oid = uuid.UUID(org)
    await _publish_book(db, 1, 1_000_000, T0)
    async with db.begin() as c:
        await store.order(c, oid, "a", Order("gift", 1, 4, days=7), T0)
        await store.order(c, oid, "b", Order("gift", 1, 40, days=10), T0)
        await store.order(c, oid, "x", Order("paid", 1, 100), T0)
    await _publish_book(db, 2, 1_000_000, T0 + timedelta(hours=2))
    await _publish_book(
        db,
        3,
        1_000_000,
        T0 + timedelta(hours=4),
        content={**_book(1_000_000), "points": {"points_per_yuan": 150}},
    )
    worker = Settler(db, valkey, trial_point_orgs=frozenset({oid}))
    assert await worker.settle(_event(org, "three"))
    async with db.begin() as c:
        assert await c.scalar(text("SELECT count(*) FROM point_rate")) == 2
        remain = {b.id: b.remaining for b in await store.batches(c, oid)}
        assert remain == {"a": 0, "b": 14, "x": 100}
        for req in (
            Order("refund", 3, 1, batch="b"),
            Order("refund", 3, 101, batch="x"),
            Order("refund", 3, 1, batch="none"),
        ):
            with pytest.raises(WalletError):
                await store.order(c, oid, "bad", req, T0)
        await store.order(
            c, oid, "refund", Order("refund", 3, 100, batch="x"), T0 + timedelta(days=2)
        )
        assert await c.scalar(text("SELECT micros FROM point_funds WHERE key='refund'")) == -10000
        with pytest.raises(WalletError):
            await store.order(c, oid, "refund", Order("refund", 3, 1, batch="x"), T0)
        report = await store.reconcile(c, oid, T0 + timedelta(days=2))
        assert not report.discrepancies and report.funds_micros == 0


async def test_insufficient_points_roll_back_and_no_cash_fallback(
    portal_db: AsyncEngine,
    valkey: "redis.Redis",
) -> None:
    db = portal_db
    org = await _org(db, 10000)
    oid = uuid.UUID(org)
    await _publish_book(db, 1, 1_000_000, T0)
    async with db.begin() as c:
        await store.order(c, oid, "only", Order("paid", 1, 20), T0)
    state = BillingState(valkey)
    await _sync(db, state, org)
    holds = [await _hold(state, org, 4000, 1, "standard") for _ in range(2)]
    worker = Settler(db, valkey, trial_point_orgs=frozenset({oid}))
    results = await asyncio.gather(
        *(worker.settle(_event(org, h)) for h in holds), return_exceptions=True
    )
    assert sum(isinstance(r, WalletError) for r in results) == 1
    assert len(await _records(db, org)) == 1
    assert await _paid(db, org) == 10000
    async with db.begin() as c:
        assert await c.scalar(text("SELECT count(*) FROM point_rounding")) == 1
        assert (await store.batches(c, oid))[0].remaining == 0
        await c.execute(text("UPDATE usage_record SET bill_micros=1"))
        report = await store.reconcile(c, oid, T0, save=True)
        assert report.discrepancies
        with pytest.raises(WalletError, match="冻结"):
            await store.order(c, oid, "other", Order("paid", 1, 1), T0)


async def test_cycle_upgrade_and_cancellation(portal_db: AsyncEngine) -> None:
    db = portal_db
    await _publish_book(db, 1, 1_000_000, T0)
    oid = uuid.UUID(await _org(db, 0))
    async with db.begin() as c:
        basic = Order("plan", 1, 1000, unit="requests", price_micros=31000)
        await store.order(c, oid, "base", basic, T0)
        later = T0 + timedelta(days=10)
        await store.order(
            c, oid, "plus", Order("upgrade", 1, 2000, "requests", 62000, batch="base"), later
        )
        assert await c.scalar(text("SELECT micros FROM point_funds WHERE key='plus'")) == 41000
        next_plan = Order("downgrade", 1, 1000, "requests", 31000, batch="plus")
        await store.order(c, oid, "next", next_plan, later)
        assert not await store.order(c, oid, "next", next_plan, later)
        with pytest.raises(WalletError):
            await store.order(c, oid, "another", next_plan, later)
        end = store.period_end(later, 1)
        assert await store.expire(c, oid, end) == 1
        assert await store.expire(c, oid, end) == 0
        await store.order(c, oid, "stop", Order("cancel", 1, batch="next"), end)
        report = await store.reconcile(c, oid, end)
        assert not report.discrepancies and report.funds_micros == 72000
