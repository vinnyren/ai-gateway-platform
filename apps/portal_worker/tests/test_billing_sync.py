"""预扣兜底：PG → Valkey 副本重算（与结算交错时不重复扣），到期预扣按 SpendLogs 补结算或释放。"""

import contextlib
import uuid
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from worker_billing import T0, _event, _hold, _org, _paid, _publish_book

from gw_contracts.billing_state import DUE_KEY, BillingState, HoldRequest, ReserveResult
from gw_contracts.events import UsageEvent
from gw_contracts.litellm_admin import LiteLLMAdminError
from portal_worker.billing_sync import BillingSync
from portal_worker.settlement import Settler


class FakeLiteLLM:
    def __init__(self, logs: list[dict[str, Any]] | None = None, fail: bool = False) -> None:
        self.logs = logs or []
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    async def spend_logs_for_call(self, key_hash: str, call_id: str) -> list[dict[str, Any]]:
        self.calls.append((key_hash, call_id))
        if self.fail:
            raise LiteLLMAdminError(0, "ConnectError")
        return self.logs


async def _token(pg: AsyncEngine, org: str) -> str:
    member, token = uuid.uuid4(), uuid.uuid4()
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO member (id, customer_org_id, idp_subject, display_name, role, status)"
                " VALUES (:m, :o, :s, 'm', 'org_admin', 'active')"
            ),
            {"m": member, "o": uuid.UUID(org), "s": f"sub-{member}"},
        )
        await conn.execute(
            text(
                "INSERT INTO api_token (id, customer_org_id, member_id, alias, models, status,"
                " litellm_key_hash) VALUES (:t, :o, :m, 'a', '{}', 'ACTIVE', :h)"
            ),
            {"t": token, "o": uuid.UUID(org), "m": member, "h": f"hash-{token}"},
        )
    return str(token)


async def _hold_for(state: BillingState, org: str, token: str, amount: int, now_ms: int) -> str:
    hold_id = uuid.uuid4().hex
    request = HoldRequest(hold_id, org, "call-lost", token, 1, "standard", amount, 600)
    assert await state.reserve(request, now_ms=now_ms) is ReserveResult.OK
    return hold_id


async def test_resync_mirrors_pg_and_subtracts_open_holds(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    sync = BillingSync(portal_db, valkey, None)
    state = sync.state
    org = await _org(portal_db, paid=10_000, credit=5_000)
    pending = await _org(portal_db, paid=0)
    async with portal_db.begin() as conn:
        await conn.execute(
            text("UPDATE customer_org SET status = 'pending' WHERE id = :o"),
            {"o": uuid.UUID(pending)},
        )
    assert await sync.resync_all() >= 2
    account = await state.account(org)
    assert account is not None
    assert (account["status"], account["paid"], account["credit"], account["limit"]) == (
        "active",
        10_000,
        5_000,
        5_000,
    )
    pending_account = await state.account(pending)
    assert pending_account is not None and pending_account["status"] == "pending"

    await _hold(state, org, 3_000, 1, "standard")
    await sync.resync_all()
    account = await state.account(org)
    assert account is not None and account["paid"] == 7_000  # 未结预扣仍扣着


async def test_resync_between_pg_commit_and_valkey_settle_does_not_double_charge(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    """结算已在 PG 入账、Valkey 退差还没做时 resync：预扣被收掉，迟到的退差是空操作。"""
    await _publish_book(portal_db, 1, 1_000_000, T0)
    sync = BillingSync(portal_db, valkey, None)
    state = sync.state
    org = await _org(portal_db, paid=10_000)
    await sync.resync_all()
    hold_id = await _hold(state, org, 5_000, 1, "standard")
    event = _event(org, hold_id)

    settler = Settler(portal_db, valkey)
    real_settle = settler.state.settle
    calls: list[Any] = []

    async def crash_before_valkey(*args: Any) -> bool:  # 模拟提交后、退差前崩溃
        calls.append(args)
        raise ConnectionError("worker died")

    settler.state.settle = crash_before_valkey  # type: ignore[method-assign,assignment]
    with contextlib.suppress(ConnectionError):
        await settler.settle(event)
    assert calls and await _paid(portal_db, org) == 8_000

    await sync.resync_all()
    account = await state.account(org)
    assert account is not None and account["paid"] == 8_000
    assert await state.hold(hold_id) is None
    # 重投后的结算：PG 已有记录，Valkey 退差是空操作，副本不再变化
    settler.state.settle = real_settle  # type: ignore[method-assign]
    await settler.settle(event)
    account = await state.account(org)
    assert account is not None and account["paid"] == 8_000
    assert await _paid(portal_db, org) == 8_000


async def test_sweep_recovers_lost_callback_from_spend_logs(
    portal_db: AsyncEngine, valkey: "redis.Redis", stream: str
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=10_000)
    token = await _token(portal_db, org)
    logs = [
        {"litellm_call_id": "other-call", "prompt_tokens": 9},
        {
            "request_id": "chatcmpl-1",
            "litellm_call_id": "call-lost",
            "model_group": "chat",
            "model_id": "chan-1",
            "spend": 0.001,
            "status": "success",
            "endTime": "2026-12-02T00:00:00Z",
            "metadata": {
                "usage_object": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 500,
                    "prompt_tokens_details": {"cached_tokens": 200},
                }
            },
        },
    ]
    litellm = FakeLiteLLM(logs)
    sync = BillingSync(portal_db, valkey, litellm, stream=stream)  # type: ignore[arg-type]
    await sync.resync_all()
    hold_id = await _hold_for(sync.state, org, token, 5_000, now_ms=1_000)

    assert (await sync.sweep_due(now_ms=500_000)).recovered == 0  # 未到期
    result = await sync.sweep_due(now_ms=700_000)
    assert result.recovered == 1 and litellm.calls == [(f"hash-{token}", "call-lost")]
    entries: Any = await valkey.xrange(stream)
    [(_, fields)] = entries[-1:]
    event = UsageEvent.model_validate_json(fields[b"event"])
    assert (event.hold_id, event.call_id, event.model, event.price_version) == (
        hold_id,
        "call-lost",
        "chat",
        1,
    )
    assert (event.usage.input_tokens, event.usage.cache_read_tokens) == (800, 200)
    # 发回结算流后推后到期，不会立刻重复发
    assert (await sync.sweep_due(now_ms=700_001)).recovered == 0

    settled = await Settler(portal_db, valkey).settle(event)
    assert settled is not None and settled.bill_micros == 2_000
    assert await sync.state.hold(hold_id) is None
    account = await sync.state.account(org)
    assert account is not None and account["paid"] == 8_000


async def test_sweep_releases_or_defers(portal_db: AsyncEngine, valkey: "redis.Redis") -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=10_000)
    token = await _token(portal_db, org)

    # 查不到用量（调用没有发生或没有用量）：释放
    sync = BillingSync(portal_db, valkey, FakeLiteLLM([]))  # type: ignore[arg-type]
    await sync.resync_all()
    released = await _hold_for(sync.state, org, token, 4_000, now_ms=1_000)
    assert (await sync.sweep_due(now_ms=700_000)).released == 1
    assert await sync.state.hold(released) is None
    account = await sync.state.account(org)
    assert account is not None and account["paid"] == 10_000

    # LiteLLM 不可用：推后重试，预扣保留
    failing = BillingSync(portal_db, valkey, FakeLiteLLM(fail=True))  # type: ignore[arg-type]
    deferred = await _hold_for(failing.state, org, token, 4_000, now_ms=1_000)
    assert (await failing.sweep_due(now_ms=700_000)).deferred == 1
    assert await failing.state.hold(deferred) is not None
    score = await valkey.zscore(DUE_KEY, deferred)
    assert score is not None and score > 700_000


async def test_sweep_refunds_holds_already_settled_in_pg(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=10_000)
    token = await _token(portal_db, org)
    sync = BillingSync(portal_db, valkey, FakeLiteLLM())  # type: ignore[arg-type]
    await sync.resync_all()
    hold_id = await _hold_for(sync.state, org, token, 5_000, now_ms=1_000)
    settler = Settler(portal_db, valkey)

    async def crash(*args: Any) -> bool:
        raise ConnectionError("worker died")

    settler.state.settle = crash  # type: ignore[method-assign,assignment]
    with contextlib.suppress(ConnectionError):
        await settler.settle(_event(org, hold_id))
    assert (await sync.sweep_due(now_ms=700_000)).refunded == 1
    account = await sync.state.account(org)
    assert account is not None and account["paid"] == 8_000
