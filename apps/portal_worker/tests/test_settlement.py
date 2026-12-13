"""客户组织结算：按预扣记下的版本与等级复算 → PG 账本＋usage_record → Valkey 退差。

PG 用门户的全部迁移建库（账本的约束与触发器都在），Valkey、ClickHouse 为真实服务。
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts import ledger_store
from gw_contracts.billing_state import AccountState, BillingState, HoldRequest, ReserveResult
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import PrincipalKind, UsageEvent, UsageTokens
from gw_domain.ledger import Account, top_up
from portal_worker.settlement import Settler
from portal_worker.usage_sink import UsageSink

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _rule(input_: int, output: int) -> dict[str, Any]:
    return {"currency": "CNY", "input": input_, "output": output}


def _book(ratio_ppm: int) -> dict[str, Any]:
    """chat 基准成本 1 元 / 2 元每百万 token；standard 等级 ×1，vip ×0.5。"""
    return {
        "fx_rates": {},
        "tiers": {"standard": 1_000_000, "vip": 500_000},
        "models": {"chat": {"base_cost": _rule(1_000_000, 2_000_000), "ratio_ppm": ratio_ppm}},
        "channels": {"chan-1": {"model": "chat", "cost": _rule(500_000, 1_000_000)}},
        "exclusive": {},
    }


async def _publish_book(pg: AsyncEngine, version: int, ratio_ppm: int, at: datetime) -> None:
    approval = uuid.uuid4()
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO approval (id, type, target_type, target_id, payload, reason,"
                " status, maker, checker) VALUES (:id, 'price_book_publish', 'price_book',"
                " 'price_book', '{}', 'r', 'applied', 'm', 'c')"
            ),
            {"id": approval},
        )
        await conn.execute(
            text(
                "INSERT INTO price_book (version, content, approval_id, maker, checker,"
                " published_at) VALUES (:v, CAST(:c AS jsonb), :a, 'm', 'c', :at)"
            ),
            {"v": version, "c": json.dumps(_book(ratio_ppm)), "a": approval, "at": at},
        )


async def _org(pg: AsyncEngine, paid: int, tier: str = "standard", credit: int = 0) -> str:
    org = uuid.uuid4()
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO customer_org (id, name, status, billing_mode, price_tier,"
                " credit_limit_micros, kyc_status) VALUES (:id, 'o', 'active', 'prepaid', :tier,"
                " :credit, 'verified')"
            ),
            {"id": org, "tier": tier, "credit": credit},
        )
        if paid:
            await ledger_store.post(
                conn,
                top_up(org, paid, Account.CLEARING_ALIPAY),
                kind="top_up",
                idempotency_key=f"pay:{org}",
                actor="test",
                customer_org_id=org,
            )
    return str(org)


async def _sync(pg: AsyncEngine, state: BillingState, org: str) -> None:
    async with pg.connect() as conn:
        b = await ledger_store.balances(conn, uuid.UUID(org))
    await state.resync(org, AccountState("active", b.gifted_micros, b.paid_micros, 0, 0))


async def _hold(state: BillingState, org: str, amount: int, version: int, tier: str) -> str:
    hold_id = uuid.uuid4().hex
    request = HoldRequest(hold_id, org, "call", "tok", version, tier, amount, 600)
    assert await state.reserve(request) is ReserveResult.OK
    return hold_id


def _event(org: str, hold_id: str | None, **overrides: Any) -> UsageEvent:
    fields: dict[str, Any] = {
        "call_id": f"call-{uuid.uuid4().hex[:6]}",
        "principal_kind": PrincipalKind.CUSTOMER_ORG,
        "principal_id": org,
        "token_id": "tok",
        "model": "chat",
        "channel_id": "chan-1",
        # 1000 输入 + 500 输出
        "usage": UsageTokens(input_tokens=1000, output_tokens=500),
        "response_cost": 0.0011,
        "succeeded": True,
        "occurred_at": T0 + timedelta(days=1),
        "hold_id": hold_id,
    }
    return UsageEvent.model_validate(fields | overrides)


async def _records(pg: AsyncEngine, org: str) -> list[Any]:
    async with pg.connect() as conn:
        return list(
            await conn.execute(
                text(
                    "SELECT bill_micros, cost_micros, price_version, price_tier, unpriced,"
                    " ledger_txn_id FROM usage_record WHERE customer_org_id = :o"
                ),
                {"o": uuid.UUID(org)},
            )
        )


async def _paid(pg: AsyncEngine, org: str) -> int:
    async with pg.connect() as conn:
        return (await ledger_store.balances(conn, uuid.UUID(org))).paid_micros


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
