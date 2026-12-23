"""套餐桶与令牌限额：预扣脚本的选择顺序、窗口、结算修正与 resync 重建（真实 Valkey）。"""

import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import redis.asyncio as redis

from gw_contracts.billing_state import (
    HOLD_PREFIX,
    PLAN_USAGE_PREFIX,
    TOKEN_SPEND_PREFIX,
    AccountState,
    BillingState,
    HoldRequest,
    ReserveResult,
)
from gw_domain.plans import Window, spend_fields, window_fields

VALKEY_URL = os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15")
NOW = datetime(2026, 12, 13, 4, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
DAY = 86_400_000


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


def _req(org: str, amount: int, *, token: str = "tok", model: str = "chat") -> HoldRequest:
    return HoldRequest(
        hold_id=uuid.uuid4().hex,
        org_id=org,
        call_id="call",
        token_id=token,
        price_version=1,
        tier="standard",
        amount_micros=amount,
        timeout_s=600,
        model=model,
        est_tokens=1_000,
    )


def _bucket(
    bucket_id: str, unit: str, limit: int, window: str, *, models: list[str] | None = None
) -> dict[str, object]:
    return {
        "id": bucket_id,
        "models": models or ["chat"],
        "unit": unit,
        "limit": limit,
        "window": window,
        "exp": NOW_MS + DAY,
    }


ACCT = AccountState("active", 0, 10_000, 0, 0)


async def test_plan_bucket_first_then_balance(state: BillingState) -> None:
    org = str(uuid.uuid4())
    tokens = _bucket(uuid.uuid4().hex, "tokens", 2_500, "rolling_5h")
    other = _bucket(uuid.uuid4().hex, "requests", 5, "daily", models=["other"])
    await state.resync(org, ACCT, plans=[other, tokens])

    # 每次估算 1000 token：两笔落在套餐上，第三笔余量不够，整笔走余额
    first, second, third = _req(org, 600), _req(org, 600), _req(org, 600)
    assert await state.reserve(first, NOW_MS) is ReserveResult.PLAN
    assert await state.reserve(second, NOW_MS) is ReserveResult.PLAN
    assert await state.reserve(third, NOW_MS) is ReserveResult.OK
    account = await state.account(org)
    assert account is not None and account["paid"] == 9_400

    hold = await state.hold(first.hold_id)
    current, _ = window_fields(Window.ROLLING_5H, NOW)
    assert hold is not None and (hold.plan_bucket_id, hold.plan_field, hold.plan_units) == (
        tokens["id"],
        current,
        1_000,
    )
    # 实际只用了 300 token：桶内修正，余额不动
    assert await state.settle(org, first.hold_id, 0, plan_units=300)
    usage = await state.valkey.hget(PLAN_USAGE_PREFIX + str(tokens["id"]), current)
    assert int(usage or 0) == 1_300
    assert await state.reserve(_req(org, 600), NOW_MS) is ReserveResult.PLAN

    # 5 小时窗口滑过之后余量恢复
    later = NOW_MS + 5 * 3_600_000 + 1
    assert await state.reserve(_req(org, 600), later) is ReserveResult.PLAN

    # 过期的桶与不覆盖模型的桶都不用
    await state.resync(org, ACCT, plans=[{**tokens, "exp": NOW_MS}])
    assert await state.reserve(_req(org, 600), NOW_MS) is ReserveResult.OK
    assert await state.reserve(_req(org, 600, model="x"), NOW_MS) is ReserveResult.OK


async def test_micros_and_request_buckets(state: BillingState) -> None:
    org = str(uuid.uuid4())
    money = _bucket(uuid.uuid4().hex, "micros", 1_000, "monthly")
    calls = _bucket(uuid.uuid4().hex, "requests", 1, "lifetime")
    await state.resync(org, ACCT, plans=[calls, money])
    a, b, c = _req(org, 700), _req(org, 700), _req(org, 700)
    assert await state.reserve(a, NOW_MS) is ReserveResult.PLAN  # 次数桶
    assert await state.reserve(b, NOW_MS) is ReserveResult.PLAN  # 金额桶 700/1000
    assert await state.reserve(c, NOW_MS) is ReserveResult.OK  # 金额桶不够
    hold_a, hold_b = await state.hold(a.hold_id), await state.hold(b.hold_id)
    assert hold_a is not None and hold_a.plan_field == "all"
    _, month, _ = spend_fields(NOW)
    assert hold_b is not None and (hold_b.plan_bucket_id, hold_b.plan_field) == (
        money["id"],
        month,
    )


async def test_token_limits(state: BillingState) -> None:
    org, token = str(uuid.uuid4()), uuid.uuid4().hex
    day, month, _ = spend_fields(NOW)
    await state.resync(
        org,
        ACCT,
        token_limits={token: {"daily": 1_000, "total": 5_000}},
        token_spend={token: {day: 200, "all": 3_900}},
    )
    # 日 200+900 > 1000；累计 3900+900 ≤ 5000：任一限额不够即拒绝
    assert await state.reserve(_req(org, 900, token=token), NOW_MS) is ReserveResult.TOKEN_LIMIT
    # 日 200+800 ≤ 1000，累计 3900+800 ≤ 5000：通过
    fits = _req(org, 800, token=token)
    assert await state.reserve(fits, NOW_MS) is ReserveResult.OK
    # 释放它、PG 计数清零后从头再来（resync 会把仍未结的预扣加回计数）
    assert await state.release(org, fits.hold_id)
    await state.resync(org, ACCT, token_limits={token: {"daily": 1_000, "total": 5_000}})
    ok = _req(org, 800, token=token)
    assert await state.reserve(ok, NOW_MS) is ReserveResult.OK
    spend_key = TOKEN_SPEND_PREFIX + token
    assert int(await state.valkey.hget(spend_key, day) or 0) == 800
    assert await state.reserve(_req(org, 300, token=token), NOW_MS) is ReserveResult.TOKEN_LIMIT
    # 实际只花了 100：令牌消费按实际修正
    assert await state.settle(org, ok.hold_id, 100)
    assert int(await state.valkey.hget(spend_key, month) or 0) == 100
    assert await state.reserve(_req(org, 300, token=token), NOW_MS) is ReserveResult.OK
    # 别的令牌不受影响
    assert await state.reserve(_req(org, 900, token="other"), NOW_MS) is ReserveResult.OK


@pytest.mark.parametrize("legacy", [False, True])
async def test_enabling_limits_counts_open_balance_holds_and_corrects_actuals(
    state: BillingState, legacy: bool
) -> None:
    org, token = str(uuid.uuid4()), uuid.uuid4().hex
    bucket = _bucket(uuid.uuid4().hex, "requests", 1, "daily")
    limits = {token: {"daily": 1_000}}
    day, month, total = spend_fields(NOW)
    key = TOKEN_SPEND_PREFIX + token
    await state.resync(org, ACCT, plans=[bucket])
    plan = _req(org, 900, token=token)
    balance = _req(org, 800, token=token)
    assert await state.reserve(plan, NOW_MS) is ReserveResult.PLAN
    assert await state.reserve(balance, NOW_MS) is ReserveResult.OK
    assert not await state.valkey.exists(key)  # 无限额不建计数器
    if legacy:
        await state.valkey.hdel(HOLD_PREFIX + balance.hold_id, "td", "tm")
    else:
        hold = await state.hold(balance.hold_id)
        assert hold is not None and hold.spend_day_field == day
    for _ in range(2):
        await state.resync(org, ACCT, plans=[bucket], token_limits=limits)
        assert await state.valkey.hmget(key, [day, month, total]) == [b"800"] * 3
        assert await state.reserve(_req(org, 300, token=token), NOW_MS) is ReserveResult.TOKEN_LIMIT
    assert await state.settle(org, plan.hold_id, 0, plan_units=1)
    assert await state.settle(org, balance.hold_id, 300)
    assert await state.valkey.hmget(key, [day, month, total]) == [b"300"] * 3
    fits = _req(org, 700, token=token)
    assert await state.reserve(fits, NOW_MS) is ReserveResult.OK
    assert await state.release(org, fits.hold_id)
    assert await state.valkey.hmget(key, [day, month, total]) == [b"300"] * 3


@pytest.mark.parametrize("last_day", [30, 31])
async def test_enabling_limits_across_beijing_midnight_keeps_original_windows(
    state: BillingState, last_day: int
) -> None:
    org, token = str(uuid.uuid4()), uuid.uuid4().hex
    before = datetime(2026, 12, last_day, 15, 59, 59, tzinfo=UTC)
    at = int(before.timestamp() * 1_000)
    day, month, total = spend_fields(before)
    key = TOKEN_SPEND_PREFIX + token
    await state.resync(org, ACCT)
    first = _req(org, 800, token=token)
    assert await state.reserve(first, at) is ReserveResult.OK
    after = at + 1_000
    await state.resync(
        org, ACCT, token_limits={token: {"daily": 800, "monthly": 1_000, "total": 1_200}}
    )
    assert await state.valkey.hmget(key, [day, month, total]) == [b"800"] * 3
    # 日限额已切换；同月还剩 200，跨月后只受累计余额 400 限制。
    available = 200 if last_day == 30 else 400
    assert (
        await state.reserve(_req(org, available + 1, token=token), after)
        is ReserveResult.TOKEN_LIMIT
    )
    second = _req(org, available, token=token)
    assert await state.reserve(second, after) is ReserveResult.OK
    assert await state.release(org, first.hold_id)
    assert int(await state.valkey.hget(key, day) or 0) == 0
    assert int(await state.valkey.hget(key, total) or 0) == available
    await state.resync(org, ACCT)
    assert await state.release(org, second.hold_id)
    assert not await state.valkey.exists(key)


async def test_resync_rebuilds_counters_with_open_holds(state: BillingState) -> None:
    org, token = str(uuid.uuid4()), uuid.uuid4().hex
    bucket = _bucket(uuid.uuid4().hex, "requests", 3, "daily")
    limits = {token: {"monthly": 10_000}}
    await state.resync(org, ACCT, plans=[bucket], token_limits=limits)
    on_plan = _req(org, 500, token=token)
    on_balance = replace(_req(org, 500, token=token), model="other")
    assert await state.reserve(on_plan, NOW_MS) is ReserveResult.PLAN
    assert await state.reserve(on_balance, NOW_MS) is ReserveResult.OK

    day, month, _ = spend_fields(NOW)
    # PG 里另有已结算的用量：重建 = PG ＋ 仍未结的预扣
    await state.resync(
        org,
        ACCT,
        plans=[bucket],
        plan_usage={str(bucket["id"]): {day: 1}},
        token_limits=limits,
        token_spend={token: {month: 2_000, "all": 2_000}},
    )
    usage_key = PLAN_USAGE_PREFIX + str(bucket["id"])
    assert int(await state.valkey.hget(usage_key, day) or 0) == 2
    spend: dict[bytes, bytes] = await state.valkey.hgetall(TOKEN_SPEND_PREFIX + token)  # type: ignore[assignment]
    assert {k.decode(): int(v) for k, v in spend.items()} == {
        month: 2_500,
        "all": 2_500,
        day: 500,
    }

    # 套餐与限额都取消：计数键、限额键、套餐键全部清掉，之后不再重建
    await state.resync(org, ACCT)
    assert not await state.valkey.exists(usage_key, TOKEN_SPEND_PREFIX + token)
    assert not await state.valkey.exists("gw:toklim:" + token, "gw:plans:" + org)
    assert await state.settle(org, on_plan.hold_id, 0, plan_units=1)
    assert not await state.valkey.exists(usage_key)
