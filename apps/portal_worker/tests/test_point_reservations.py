"""真实 PG 与 Valkey 上的额度冻结、退差、并发和窗口切换。"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from worker_billing import T0, _book, _event, _org, _paid, _publish_book, _token

from gw_contracts import point_store
from gw_contracts.billing_state import TOKEN_SPEND_PREFIX, HoldRequest, ReserveResult
from gw_contracts.point_store import Order
from gw_contracts.price_release import effective_version
from gw_contracts.price_snapshot import CURRENT_KEY, load, version_key
from portal_worker.billing_sync import BillingSync
from portal_worker.price_sync import sync_once
from portal_worker.settlement import Settler


async def test_gateway_points_double_gate_rebuild_and_redelivery(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, 10000)
    token = await _token(portal_db, org)
    oid = uuid.UUID(org)
    async with portal_db.begin() as db:
        await db.execute(
            text("""
            INSERT INTO point_policy(org,revision,enabled,fallback,addon_first,concurrency,rpm)
            VALUES(:org,1,true,'points',false,1,5)
        """),
            {"org": oid},
        )
        await db.execute(text("UPDATE api_token SET limit_total_micros=5000"))
        for name, order in [
            ("cash", Order("paid", 1, 15)),
            ("gift", Order("gift", 1, 10, days=8)),
            ("near", Order("gift", 1, 3, days=3)),
            ("pkg", Order("plan", 1, 1, "requests")),
            ("extra", Order("addon", 1, 1, "requests")),
        ]:
            await point_store.order(db, oid, name, order, T0)
    sync = BillingSync(portal_db, valkey, None)
    worker = Settler(portal_db, valkey)
    now = T0 + timedelta(days=1)
    stamp = int(now.timestamp() * 1000)

    async def attempt(amount: int = 2500) -> tuple[ReserveResult, str]:
        key = uuid.uuid4().hex
        req = HoldRequest(
            key,
            org,
            "call",
            token,
            1,
            "standard",
            amount,
            600,
            model="chat",
            est_tokens=2100,
            point_units=amount // 100,
        )
        return (await sync.state.reserve(req, stamp), key)

    await sync.resync_all(now)
    results = await asyncio.gather(*(attempt() for _ in range(8)))
    success = [k for status, k in results if status == ReserveResult.POINTS]
    assert len(success) == 1
    assert sum(1 for status, _ in results if status == ReserveResult.PLAN_BUSY) == 7
    h = await sync.state.hold(success[0])
    assert h and h.point_holds == {"pkg": 1}
    await sync.resync_all(now)
    async with portal_db.begin() as db:
        assert await db.scalar(text("SELECT held FROM point_policy")) == 1
    assert await sync.state.release(org, success[0])
    assert not await sync.state.release(org, success[0])
    for lot in ["pkg", "extra"]:
        accepted, key = await attempt()
        assert accepted == ReserveResult.POINTS
        h = await sync.state.hold(key)
        assert h and h.point_holds == {lot: 1}
        event = _event(org, key, token_id=token)
        first, replay = await asyncio.gather(worker.settle(event), worker.settle(event))
        assert first and first == replay and first.bill_micros == 0
        await sync.resync_all(now)
    assert (await attempt())[0] == ReserveResult.TOKEN_LIMIT
    assert int(await valkey.hget(TOKEN_SPEND_PREFIX + token, "all") or 0) == 4000
    async with portal_db.begin() as db:
        await db.execute(text("UPDATE api_token SET limit_total_micros=50000"))
    await sync.resync_all(now)
    accepted, key = await attempt()
    assert accepted == ReserveResult.POINTS
    h = await sync.state.hold(key)
    assert h and h.point_holds == {"near": 3, "gift": 10, "cash": 12}
    await sync.resync_all(now)
    await worker.settle(_event(org, key, token_id=token))
    assert int(await valkey.hget("gw:lots:" + org, "cash") or 0) == 8
    assert (await attempt())[0] == ReserveResult.POINT_LIMIT
    async with portal_db.begin() as db:
        assert not (await point_store.reconcile(db, oid, now)).discrepancies
        await db.execute(text("UPDATE point_policy SET fallback='points_cash',revision=2"))
    await sync.resync_all(now)
    accepted, key = await attempt()
    assert accepted == ReserveResult.OK
    await worker.settle(_event(org, key, token_id=token))
    assert await _paid(portal_db, org) == 8000
    assert (await attempt())[0] == ReserveResult.PLAN_RATE


async def test_sync_price_schedule_and_frozen_snapshot(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    org = uuid.UUID(await _org(portal_db, 0))
    now = datetime.now(UTC)
    v = 906601
    await _publish_book(portal_db, v, 1_000_000, now - timedelta(days=1))
    await _publish_book(
        portal_db,
        v + 1,
        1_000_000,
        now - timedelta(minutes=1),
        content={**_book(1_000_000), "points": {"points_per_yuan": 175}},
    )
    ends = now + timedelta(hours=1)
    async with portal_db.begin() as db:
        await db.execute(
            text("""
           INSERT INTO price_release(version,base,orgs,starts,ends)
           VALUES(:v,:base,:orgs,:starts,:ends)
        """),
            {"v": v + 1, "base": v, "orgs": [org], "starts": now, "ends": ends},
        )
        assert await effective_version(db, org, now) == v + 1
        assert await effective_version(db, None, now) == v
        assert await effective_version(db, org, ends) == v
    previous = await valkey.get(CURRENT_KEY)
    try:
        assert await sync_once(portal_db, valkey) == v + 1
        snap = await load(valkey, v + 1)
        assert snap
        ms = int(now.timestamp() * 1000)
        assert snap.effective(str(org), ms - 1).version == v
        assert snap.effective(str(org), ms).sell["points"]["points_per_yuan"] == 175
        assert snap.effective(str(uuid.uuid4()), ms).version == v
        assert snap.effective(str(org), int(ends.timestamp() * 1000)).version == v
    finally:
        await valkey.delete(version_key(v + 1), CURRENT_KEY)
        if previous:
            await valkey.set(CURRENT_KEY, previous)


async def test_bundle_settlement_proration_and_reconciliation(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    from gw_contracts.bundles import BundleEvidence, Stage
    from gw_domain.pricing import Usage

    book = _book(1000000)
    book["models"]["chat"]["base_cost"]["per_request"] = 10000
    for name in ["a", "b"]:
        book["models"][name] = {
            "base_cost": {"currency": "CNY", "input": 9000000, "output": 0},
            "ratio_ppm": 1000000,
        }
        book["channels"][name] = {"model": name, "cost": book["models"][name]["base_cost"]}
    await _publish_book(portal_db, 1, 1000000, T0, content=book)
    org = await _org(portal_db, 10000)
    token = await _token(portal_db, org)
    oid = uuid.UUID(org)
    async with portal_db.begin() as db:
        await db.execute(
            text("""
            INSERT INTO point_policy(org,revision,enabled,fallback,addon_first,concurrency,rpm)
            VALUES(:org,1,true,'points',false,1,5)
        """),
            {"org": oid},
        )
        await point_store.order(db, oid, "cash", Order("paid", 1, 200), T0)
    sync = BillingSync(portal_db, valkey, None)
    worker = Settler(portal_db, valkey)
    now = T0 + timedelta(days=1)
    await sync.resync_all(now)
    req = HoldRequest(
        "combo", org, "call", token, 1, "standard", 10000, 600, model="chat", point_units=100
    )
    assert await sync.state.reserve(req, int(now.timestamp() * 1000)) == ReserveResult.POINTS
    ev = BundleEvidence(
        version="demo",
        threshold_bps=-1500,
        combination="pipeline",
        stages=tuple(
            Stage(model=name, channel=name, usage=Usage(input_tokens=1000), produced=name == "a")
            for name in ("a", "b")
        ),
    )
    await sync.state.attach_bundle("combo", ev)
    hold = await sync.state.hold("combo")
    assert hold and hold.bundle == ev
    event = _event(org, "combo", token_id=token)
    first = await worker.settle(event)
    assert first and first == await worker.settle(event) and first.cost_micros == 10000
    async with portal_db.begin() as db:
        row = (await db.execute(text("SELECT * FROM bundle_settlement"))).one()
        assert row.sale_micros == row.revenue_micros == 5000
        assert row.warning and row.proposed_micros == 20000 and row.margin_micros == -5000
        assert [x["cost_micros"] for x in row.stages] == [9000, 0, 1000]
        assert not (await point_store.reconcile(db, oid, now)).discrepancies
