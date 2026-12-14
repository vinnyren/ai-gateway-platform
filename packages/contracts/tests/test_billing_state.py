"""预扣 Lua 脚本：在真实 Valkey 上验证扣减顺序、拒绝原因、结算退差、resync 与并发。"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator

import pytest
import redis.asyncio as redis

from gw_contracts.billing_state import (
    AccountState,
    BillingState,
    HoldRequest,
    ReserveResult,
    billing_lag,
)

VALKEY_URL = os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15")


@pytest.fixture
async def state() -> AsyncIterator[BillingState]:
    client = redis.from_url(VALKEY_URL)
    try:
        await client.ping()
    except (OSError, redis.ConnectionError) as exc:
        await client.aclose()
        if os.environ.get("WORKER_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Valkey 不可用：{exc}")
    yield BillingState(client)
    await client.aclose()


def _org() -> str:
    return str(uuid.uuid4())


def _req(org: str, amount: int, hold: str | None = None) -> HoldRequest:
    return HoldRequest(
        hold_id=hold or uuid.uuid4().hex,
        org_id=org,
        call_id="call",
        token_id="tok",
        price_version=3,
        tier="standard",
        amount_micros=amount,
        timeout_s=600,
    )


def _acct(
    gifted: int = 0, paid: int = 0, room: int = 0, limit: int = 0, status: str = "active"
) -> AccountState:
    return AccountState(status, gifted, paid, room, limit)


async def test_reserve_order_and_rejections(state: BillingState) -> None:
    org = _org()
    assert await state.reserve(_req(org, 1)) is ReserveResult.NO_ACCOUNT
    await state.resync(org, _acct(gifted=30, paid=100, status="frozen"))
    assert await state.reserve(_req(org, 1)) is ReserveResult.INACTIVE
    # 逾期停用：授信已降为零，余额照常可用
    overdue = _org()
    await state.resync(overdue, _acct(gifted=0, paid=100, status="overdue_suspended"))
    assert await state.reserve(_req(overdue, 101)) is ReserveResult.INSUFFICIENT
    assert await state.reserve(_req(overdue, 100)) is ReserveResult.OK
    await state.resync(org, _acct(gifted=30, paid=100, room=50, limit=50))
    assert await state.reserve(_req(org, 181)) is ReserveResult.INSUFFICIENT

    first = _req(org, 80)
    assert await state.reserve(first) is ReserveResult.OK
    assert await state.reserve(first) is ReserveResult.DUPLICATE
    hold = await state.hold(first.hold_id)
    assert hold is not None
    assert (hold.gifted_micros, hold.paid_micros, hold.credit_micros) == (30, 50, 0)
    assert (hold.price_version, hold.tier, hold.due_ms - hold.created_ms) == (
        3,
        "standard",
        600_000,
    )
    second = _req(org, 90)
    assert await state.reserve(second) is ReserveResult.OK
    acct = await state.account(org)
    assert acct is not None and (acct["gifted"], acct["paid"], acct["credit"]) == (0, 0, 10)
    assert await state.open_holds(org) == sorted([first.hold_id, second.hold_id])


async def test_settle_refunds_difference_and_is_idempotent(state: BillingState) -> None:
    org = _org()
    await state.resync(org, _acct(gifted=30, paid=100))
    req = _req(org, 100)
    assert await state.reserve(req) is ReserveResult.OK
    assert await state.settle(org, req.hold_id, 40)
    acct = await state.account(org)
    assert acct is not None and (acct["gifted"], acct["paid"]) == (0, 90)
    assert not await state.settle(org, req.hold_id, 40)  # 重复结算无害
    assert await state.hold(req.hold_id) is None
    assert await state.open_holds(org) == []
    assert req.hold_id not in await state.due_holds(now_ms=2**62, limit=10_000)
    other = _req(org, 10)
    assert await state.reserve(other) is ReserveResult.OK
    assert not await state.settle(_org(), other.hold_id, 0)  # 别的组织动不了这笔预扣
    assert await state.hold(other.hold_id) is not None


async def test_settle_overflow_goes_negative_or_to_credit(state: BillingState) -> None:
    prepaid, postpaid = _org(), _org()
    await state.resync(prepaid, _acct(paid=100))
    await state.resync(postpaid, _acct(room=100, limit=100))
    for org in (prepaid, postpaid):
        req = _req(org, 100)
        assert await state.reserve(req) is ReserveResult.OK
        assert await state.settle(org, req.hold_id, 130)  # 实际消耗超过预扣
    a, b = await state.account(prepaid), await state.account(postpaid)
    assert a is not None and (a["paid"], a["credit"]) == (-30, 0)
    assert b is not None and (b["paid"], b["credit"]) == (0, -30)
    assert await state.reserve(_req(prepaid, 1)) is ReserveResult.INSUFFICIENT


async def test_resync_subtracts_open_holds_and_drops_settled_ones(state: BillingState) -> None:
    org = _org()
    await state.resync(org, _acct(paid=100))
    open_hold, settled_hold = _req(org, 30), _req(org, 20)
    for req in (open_hold, settled_hold):
        assert await state.reserve(req) is ReserveResult.OK
    # PG 已把 settled_hold 结算为 15：PG 余额 85，仍未结的只有 open_hold
    await state.resync(org, _acct(paid=85), [settled_hold.hold_id])
    acct = await state.account(org)
    assert acct is not None and acct["paid"] == 55
    assert await state.open_holds(org) == [open_hold.hold_id]
    assert await state.hold(settled_hold.hold_id) is None
    # 之后迟到的结算对已收掉的预扣是空操作
    assert not await state.settle(org, settled_hold.hold_id, 15)


async def test_concurrent_reserves_never_overdraw(state: BillingState) -> None:
    org = _org()
    await state.resync(org, _acct(paid=1_000))
    results = await asyncio.gather(*(state.reserve(_req(org, 30)) for _ in range(50)))
    assert results.count(ReserveResult.OK) == 33
    acct = await state.account(org)
    assert acct is not None and acct["paid"] == 10


async def test_due_holds(state: BillingState) -> None:
    org = _org()
    await state.resync(org, _acct(paid=100))
    req = _req(org, 1)
    assert await state.reserve(req, now_ms=1_000) is ReserveResult.OK
    assert req.hold_id in await state.due_holds(now_ms=601_000, limit=10_000)
    assert req.hold_id not in await state.due_holds(now_ms=600_999, limit=10_000)


async def test_billing_lag(state: BillingState) -> None:
    stream = f"test_lag_{uuid.uuid4().hex[:8]}"
    valkey = state.valkey
    try:
        assert await billing_lag(valkey, stream, "g") is None
        await valkey.xgroup_create(stream, "g", id="0", mkstream=True)
        for _ in range(3):
            await valkey.xadd(stream, {"event": "{}"})
        assert await billing_lag(valkey, stream, "g") == 3
        await valkey.xreadgroup("g", "c", {stream: ">"}, count=2)
        assert await billing_lag(valkey, stream, "g") == 1
    finally:
        await valkey.delete(stream)
