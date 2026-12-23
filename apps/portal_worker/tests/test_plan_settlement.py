"""套餐覆盖的调用的结算、令牌消费计数，以及 resync 从 PG 重建这些计数。"""

import uuid
from datetime import UTC, datetime, timedelta

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from worker_billing import T0, _event, _org, _paid, _publish_book, _token

from gw_contracts.billing_state import (
    PLAN_USAGE_PREFIX,
    TOKEN_SPEND_PREFIX,
    BillingState,
    HoldRequest,
    ReserveResult,
)
from gw_domain.plans import Window, spend_fields, window_fields
from portal_worker.billing_sync import BillingSync
from portal_worker.settlement import Settler


async def _subscribe(pg: AsyncEngine, org: str, now: datetime) -> str:
    """直接写一份订阅：chat 每日 1 次（次数桶）。"""
    plan, sub, bucket = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO plan (id, code, name, price_micros, duration_days, buckets)"
                " VALUES (:id, :code, 'p', 0, 30, '[]')"
            ),
            {"id": plan, "code": f"p-{plan.hex[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO plan_subscription (id, customer_org_id, plan_id, price_micros,"
                " starts_at, expires_at, created_by) VALUES (:id, :org, :plan, 0, :s, :e, 't')"
            ),
            {
                "id": sub,
                "org": uuid.UUID(org),
                "plan": plan,
                "s": now - timedelta(hours=1),
                "e": now + timedelta(days=30),
            },
        )
        await conn.execute(
            text(
                "INSERT INTO entitlement_bucket (id, subscription_id, customer_org_id, position,"
                ' models, unit, limit_value, "window")'
                " VALUES (:id, :sub, :org, 0, '{chat}', 'requests', 1, 'daily')"
            ),
            {"id": bucket, "sub": sub, "org": uuid.UUID(org)},
        )
    return str(bucket)


async def _reserve(state: BillingState, org: str, token: str, amount: int) -> tuple[str, str]:
    hold_id = uuid.uuid4().hex
    request = HoldRequest(
        hold_id, org, "call", token, 1, "standard", amount, 600, model="chat", est_tokens=10
    )
    return hold_id, (await state.reserve(request)).value


async def test_new_token_limit_covers_balance_hold_until_settlement(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=10_000)
    token = await _token(portal_db, org)
    sync = BillingSync(portal_db, valkey, None)
    await sync.resync_all()
    hold, result = await _reserve(sync.state, org, token, 3_000)
    assert result == ReserveResult.OK.value
    async with portal_db.begin() as conn:
        await conn.execute(
            text("UPDATE api_token SET limit_total_micros = 3500 WHERE id = :t"),
            {"t": uuid.UUID(token)},
        )
    await sync.resync_all()
    _, result = await _reserve(sync.state, org, token, 1_500)
    assert result == ReserveResult.TOKEN_LIMIT.value
    # 实际花费 2,000，退差后可再预扣 1,500。再次从 PG 重建应与热计数一致。
    await Settler(portal_db, valkey).settle(_event(org, hold, token_id=token))
    second, result = await _reserve(sync.state, org, token, 1_500)
    assert result == ReserveResult.OK.value
    await sync.resync_all()
    key = TOKEN_SPEND_PREFIX + token
    assert int(await valkey.hget(key, "all") or 0) == 3_500
    assert await sync.state.release(org, second)
    assert int(await valkey.hget(key, "all") or 0) == 2_000


async def test_plan_calls_settle_without_charge_and_counters_rebuild(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    now = datetime.now(UTC)
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=10_000)
    token = await _token(portal_db, org)
    async with portal_db.begin() as conn:
        await conn.execute(
            text("UPDATE api_token SET limit_monthly_micros = 100000 WHERE id = :t"),
            {"t": uuid.UUID(token)},
        )
    bucket = await _subscribe(portal_db, org, now)
    sync = BillingSync(portal_db, valkey, None)
    await sync.resync_all()
    settler = Settler(portal_db, valkey)

    on_plan, result = await _reserve(sync.state, org, token, 3_000)
    assert result == ReserveResult.PLAN.value
    on_balance, result = await _reserve(sync.state, org, token, 3_000)
    assert result == ReserveResult.OK.value  # 次数用完，走余额

    for hold_id in (on_plan, on_balance):
        await settler.settle(_event(org, hold_id, token_id=token, occurred_at=now))
    async with portal_db.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT hold_id, bill_micros, plan_bucket_id, plan_field, plan_units,"
                    " spend_day FROM usage_record WHERE customer_org_id = :o"
                ),
                {"o": uuid.UUID(org)},
            )
        ).all()
    by_hold = {r.hold_id: r for r in rows}
    day_field, _ = window_fields(Window.DAILY, now)
    plan_row, paid_row = by_hold[on_plan], by_hold[on_balance]
    assert (plan_row.bill_micros, str(plan_row.plan_bucket_id)) == (0, bucket)
    assert (plan_row.plan_field, plan_row.plan_units) == (day_field, 1)
    assert (paid_row.bill_micros, paid_row.plan_bucket_id) == (2_000, None)
    assert await _paid(portal_db, org) == 8_000  # 只有走余额的那笔扣钱

    usage_key, spend_key = PLAN_USAGE_PREFIX + bucket, TOKEN_SPEND_PREFIX + token
    day, month, _ = spend_fields(now)
    assert int(await valkey.hget(usage_key, day_field) or 0) == 1
    assert int(await valkey.hget(spend_key, month) or 0) == 2_000

    # Valkey 计数丢失：resync 从 PG 重建
    await valkey.delete(usage_key, spend_key)
    await sync.resync_all()
    assert int(await valkey.hget(usage_key, day_field) or 0) == 1
    raw: dict[bytes, bytes] = await valkey.hgetall(spend_key)  # type: ignore[assignment]
    spend = {k.decode(): int(v) for k, v in raw.items()}
    assert spend == {day: 2_000, month: 2_000, "all": 2_000}

    # 过了留存期被清理的明细（portal_api.retention）：消费已转存到令牌上，累计仍算在内
    async with portal_db.begin() as conn:
        await conn.execute(
            text("UPDATE api_token SET pruned_spend_micros = 5000 WHERE id = :t"),
            {"t": uuid.UUID(token)},
        )
    await valkey.delete(spend_key)
    await sync.resync_all()
    assert int(await valkey.hget(spend_key, "all") or 0) == 7_000
    assert int(await valkey.hget(spend_key, month) or 0) == 2_000
    _, result = await _reserve(sync.state, org, token, 3_000)
    assert result == ReserveResult.OK.value  # 套餐今天的次数仍是用完的


async def test_late_plan_usage_is_never_billed_as_cash(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    now = datetime.now(UTC)
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=10_000)
    token = await _token(portal_db, org)
    bucket = await _subscribe(portal_db, org, now)
    sync = BillingSync(portal_db, valkey, None)
    await sync.resync_all()
    hold_id, result = await _reserve(sync.state, org, token, 3_000)
    assert result == ReserveResult.PLAN.value
    original = await sync.state.hold(hold_id)
    assert original and original.plan_field
    await sync.state.release(org, hold_id)
    event = _event(
        org,
        hold_id,
        token_id=token,
        price_version=1,
        occurred_at=now,
        reservation={
            "tier": "standard",
            "created_ms": original.created_ms,
            "plan_bucket_id": bucket,
            "plan_field": original.plan_field,
        },
    )
    worker = Settler(portal_db, valkey)
    for _ in range(2):
        settled = await worker.settle(event)
        assert settled and (settled.bill_micros, settled.plan_units) == (0, 1)
    assert await _paid(portal_db, org) == 10_000
    await sync.resync_all()
    assert int(await valkey.hget(PLAN_USAGE_PREFIX + bucket, original.plan_field) or 0) == 1
