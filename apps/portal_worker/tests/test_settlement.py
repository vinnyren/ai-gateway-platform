"""客户组织结算：按预扣记下的版本与等级复算 → PG 账本＋usage_record → Valkey 退差。

PG 用门户的全部迁移建库（账本的约束与触发器都在），Valkey、ClickHouse 为真实服务。
"""

import uuid
from datetime import timedelta

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from worker_billing import T0, _book, _event, _hold, _org, _paid, _publish_book, _records, _sync

from gw_contracts.billing_state import BillingState
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import PrincipalKind, UsageTokens
from portal_worker.settlement import Settler
from portal_worker.usage_sink import UsageSink


async def test_sink_settles_customer_usage_end_to_end(
    portal_db: AsyncEngine, valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    state = BillingState(valkey)
    org = await _org(portal_db, paid=10_000)
    await _sync(portal_db, state, org)
    hold_id = await _hold(state, org, 5_000, 1, "standard")
    event = _event(org, hold_id)
    await valkey.xadd(stream, {"event": event.model_dump_json()})
    sink = UsageSink(
        valkey,
        ch,
        settler=Settler(portal_db, valkey),
        group="g",
        consumer="c",
        stream=stream,
        block_ms=50,
    )
    await sink.ensure_group()
    assert await sink.poll_once() == 1

    # 售价：1000 × 1 元 + 500 × 2 元 = 2000 微元；成本按渠道价 1000 × 0.5 + 500 × 1 = 1000
    [record] = await _records(portal_db, org)
    assert (record.bill_micros, record.cost_micros, record.price_version) == (2_000, 1_000, 1)
    assert record.ledger_txn_id is not None and not record.unpriced
    assert await _paid(portal_db, org) == 8_000
    # Valkey：预扣 5000 退回，扣实际 2000
    account = await state.account(org)
    assert account is not None and account["paid"] == 8_000
    assert await state.hold(hold_id) is None
    rows = await ch.query(
        f"SELECT bill_micros, cost_micros FROM usage_event FINAL WHERE call_id = '{event.call_id}'"
    )
    assert [(r["bill_micros"], r["cost_micros"]) for r in rows] == [(2_000, 1_000)]


async def test_redelivery_does_not_charge_twice(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    state = BillingState(valkey)
    org = await _org(portal_db, paid=10_000)
    await _sync(portal_db, state, org)
    event = _event(org, await _hold(state, org, 5_000, 1, "standard"))
    settler = Settler(portal_db, valkey)
    first = await settler.settle(event)
    second = await settler.settle(event)
    assert first == second and first is not None and first.bill_micros == 2_000
    assert len(await _records(portal_db, org)) == 1
    assert await _paid(portal_db, org) == 8_000
    account = await state.account(org)
    assert account is not None and account["paid"] == 8_000


async def test_reused_call_id_keeps_both_charges_and_replay_uses_original_identity(
    portal_db: AsyncEngine, valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    state = BillingState(valkey)
    org = await _org(portal_db, paid=10_000)
    await _sync(portal_db, state, org)
    holds = [await _hold(state, org, 5_000, 1, "standard") for _ in range(2)]
    events = [_event(org, hold, call_id="shared") for hold in holds]
    sink = UsageSink(
        valkey, ch, settler=Settler(portal_db, valkey), group="g", consumer="c", stream=stream
    )
    await sink.write(events)
    # 兜底查单与回调到达时间可能不同，按首次结算的调用号与入账日期写入同一排序键。
    replay = _event(org, holds[0], call_id="recovered", occurred_at=T0 + timedelta(days=40))
    await sink.write([events[1], replay])
    rows = await ch.query("SELECT call_id, hold_id, bill_micros FROM usage_event FINAL")
    assert sorted((r["hold_id"], r["call_id"], r["bill_micros"]) for r in rows) == [
        (hold, "shared", 2_000) for hold in sorted(holds)
    ]
    assert len(await _records(portal_db, org)) == 2
    assert await _paid(portal_db, org) == 6_000
    other = await _org(portal_db, paid=10_000)
    assert await Settler(portal_db, valkey).settle(_event(other, holds[0])) is None
    assert await _records(portal_db, other) == []


async def test_hold_tier_and_version_win_over_current_ones(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    await _publish_book(portal_db, 2, 3_000_000, T0 + timedelta(hours=1))  # 涨价到 3 倍
    state = BillingState(valkey)
    org = await _org(portal_db, paid=10_000, tier="standard")
    await _sync(portal_db, state, org)
    # 预扣时是 v1、vip：按 v1 的 vip 价结算，不受此后改价、改等级影响
    event = _event(org, await _hold(state, org, 5_000, 1, "vip"))
    settled = await Settler(portal_db, valkey).settle(event)
    assert settled is not None and settled.bill_micros == 1_000
    [record] = await _records(portal_db, org)
    assert (record.price_version, record.price_tier) == (1, "vip")


async def test_missing_hold_falls_back_to_org_tier_and_version_in_force(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    await _publish_book(portal_db, 2, 3_000_000, T0 + timedelta(days=2))
    org = await _org(portal_db, paid=10_000, tier="vip")
    # 预扣已被兜底释放；调用发生在 v2 发布之前 → v1、组织当前等级 vip
    settled = await Settler(portal_db, valkey).settle(_event(org, "gone"))
    assert settled is not None and (settled.bill_micros, settled.price_version) == (1_000, 1)
    later = _event(org, "gone-2", occurred_at=T0 + timedelta(days=3))
    settled = await Settler(portal_db, valkey).settle(later)
    assert settled is not None and (settled.bill_micros, settled.price_version) == (3_000, 2)
    assert await _paid(portal_db, org) == 6_000


async def test_unpriced_model_is_recorded_not_billed(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    state = BillingState(valkey)
    org = await _org(portal_db, paid=10_000)
    await _sync(portal_db, state, org)
    hold_id = await _hold(state, org, 5_000, 1, "standard")
    settled = await Settler(portal_db, valkey).settle(
        _event(org, hold_id, model="removed", channel_id="unknown")
    )
    assert settled is not None and settled.bill_micros == 0
    [record] = await _records(portal_db, org)
    # 渠道未定价时成本退回 LiteLLM 的 response_cost：0.0011 元 = 1100 微元
    assert record.unpriced and record.ledger_txn_id is None and record.cost_micros == 1_100
    account = await state.account(org)
    assert account is not None and account["paid"] == 10_000  # 预扣全额退回


async def test_hold_of_another_org_is_ignored(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    state = BillingState(valkey)
    victim = await _org(portal_db, paid=10_000, tier="vip")
    other = await _org(portal_db, paid=10_000)
    await _sync(portal_db, state, victim)
    hold_id = await _hold(state, victim, 5_000, 1, "vip")
    settled = await Settler(portal_db, valkey).settle(_event(other, hold_id))
    # other 按自己的等级（standard）计费，victim 的预扣不动
    assert settled is not None and settled.bill_micros == 2_000
    assert await state.hold(hold_id) is not None


async def test_department_events_are_not_settled(
    portal_db: AsyncEngine, valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    event = _event(
        str(uuid.uuid4()), None, principal_kind=PrincipalKind.DEPARTMENT, response_cost=0.002
    )
    await valkey.xadd(stream, {"event": event.model_dump_json()})
    sink = UsageSink(
        valkey,
        ch,
        settler=Settler(portal_db, valkey),
        group="g",
        consumer="c",
        stream=stream,
        block_ms=50,
    )
    await sink.ensure_group()
    assert await sink.poll_once() == 1
    async with portal_db.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM usage_record")) == 0
    rows = await ch.query(
        f"SELECT bill_micros, cost_micros FROM usage_event FINAL WHERE call_id = '{event.call_id}'"
    )
    assert [(r["bill_micros"], r["cost_micros"]) for r in rows] == [(None, 2_000)]


async def test_department_rerank_uses_frozen_version_and_never_touches_customer_funds(
    portal_db: AsyncEngine, valkey: "redis.Redis", ch: ClickHouse, stream: str
) -> None:
    for version, price in ((1, 123), (2, 456)):
        book = _book(1_000_000)
        book["channels"]["chan-1"]["cost"]["per_request"] = price
        await _publish_book(
            portal_db, version, 1_000_000, T0 + timedelta(hours=version), content=book
        )
    state = BillingState(valkey)
    org = await _org(portal_db, paid=10_000)
    await _sync(portal_db, state, org)
    hold = await _hold(state, org, 2_000, 1, "standard")
    sink = UsageSink(
        valkey, ch, settler=Settler(portal_db, valkey), group="g", consumer="c", stream=stream
    )
    event = _event(
        org,
        None,
        principal_kind=PrincipalKind.DEPARTMENT,
        call_id="rerank",
        usage=UsageTokens(),
        response_cost=0,
        price_version=1,
    )
    events = [
        event,
        event.model_copy(update={"call_id": "fallback", "price_version": None}),
        event.model_copy(update={"call_id": "unknown", "price_version": 12}),
        event.model_copy(
            update={"call_id": "unpriced", "channel_id": "unknown", "response_cost": None}
        ),
    ]
    await sink.write(events)
    await sink.write(events)
    rows = await ch.query(
        "SELECT call_id, price_version, cost_micros, cost_reported, bill_micros"
        " FROM usage_event FINAL ORDER BY call_id"
    )
    assert [
        (r["call_id"], r["price_version"], r["cost_micros"], r["cost_reported"], r["bill_micros"])
        for r in rows
    ] == [
        ("fallback", 2, 456, True, None),
        ("rerank", 1, 123, True, None),
        ("unknown", 12, 0, False, None),
        ("unpriced", 1, 0, False, None),
    ]
    assert await _records(portal_db, org) == []
    assert await _paid(portal_db, org) == 10_000
    assert await state.hold(hold) is not None
    customer = _event(org, hold, usage=UsageTokens(), response_cost=None)
    await sink.write([customer])
    [record] = await _records(portal_db, org)
    assert record.cost_micros == 123


async def test_late_settlement_honours_quote_after_price_and_tier_change(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    await _publish_book(portal_db, 2, 3_000_000, T0 + timedelta(hours=1))
    org = await _org(portal_db, paid=10_000, tier="standard")
    event = _event(
        org,
        "released",
        price_version=1,
        reservation={"tier": "vip", "created_ms": int(T0.timestamp() * 1000)},
    )
    worker = Settler(portal_db, valkey)
    for _ in range(2):
        settled = await worker.settle(event)
        assert settled and (settled.price_version, settled.bill_micros) == (1, 1000)
    assert await _paid(portal_db, org) == 9000
    [record] = await _records(portal_db, org)
    assert record.price_tier == "vip"
