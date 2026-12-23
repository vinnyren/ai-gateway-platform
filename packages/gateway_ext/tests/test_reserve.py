"""pre-call 预扣：在真实 Valkey 上走一遍快照查价 → 预扣 → 写回预扣 id，以及各种拒绝。"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
import redis.asyncio as redis
from litellm.proxy._types import ProxyException

from gateway_ext.billing import BILLING_FIELD, Reserver, _prompt_bytes, billing_stash
from gateway_ext.usage import build_usage_event
from gw_contracts.billing_state import AccountState, BillingState
from gw_contracts.price_snapshot import CURRENT_KEY, PriceSnapshot, publish, version_key

VALKEY_URL = os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15")
VERSION = 900_001  # 测试专用版本号，避免与其他测试的快照冲突

SELL = {
    "tiers": {
        "standard": {"chat": {"currency": "CNY", "input": 1_000_000, "output": 2_000_000}},
        "vip": {"chat": {"currency": "CNY", "input": 500_000, "output": 1_000_000}},
    },
    "exclusive": {},
}


@pytest.fixture
async def valkey() -> AsyncIterator["redis.Redis"]:
    client = redis.from_url(VALKEY_URL)
    try:
        await client.ping()
    except (OSError, redis.ConnectionError) as exc:
        await client.aclose()
        if os.environ.get("WORKER_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Valkey 不可用：{exc}")
    previous = await client.get(CURRENT_KEY)
    await publish(client, PriceSnapshot(version=VERSION, sell=SELL))
    yield client
    if previous is None:
        await client.delete(CURRENT_KEY)
    else:
        await client.set(CURRENT_KEY, previous)
    await client.delete(version_key(VERSION))
    await client.aclose()


def _auth(org: str, tier: str = "standard", token: str = "tok-1") -> SimpleNamespace:
    return SimpleNamespace(
        metadata={"kind": "customer", "token_id": token, "gw_customer_org_id": org},
        team_metadata={"price_tier": tier},
    )


def _data(**extra: Any) -> dict[str, Any]:
    return {
        "model": "chat",
        "messages": [{"role": "user", "content": "x" * 989}],
        "max_tokens": 1000,
        "litellm_call_id": "call-1",
        "metadata": {},
        **extra,
    }


async def _funded(valkey: "redis.Redis", paid: int, status: str = "active") -> str:
    org = str(uuid.uuid4())
    await BillingState(valkey).resync(org, AccountState(status, 0, paid, 0, 0))
    return org


async def _rejected(reserver: Reserver, auth: Any, data: dict[str, Any]) -> ProxyException:
    with pytest.raises(ProxyException) as info:
        await reserver.reserve(auth, data)
    return info.value


async def test_reserve_stashes_hold_and_event_carries_it(valkey: "redis.Redis") -> None:
    org = await _funded(valkey, 10_000)
    reserver = Reserver(valkey, refresh_s=0)
    data = _data()
    # 客户端自带的同名字段被丢弃，换成网关自己的预扣 id
    data["metadata"][BILLING_FIELD] = {"hold_id": "forged", "price_version": 1}
    data["metadata"]["tags"] = ["forged"]
    auth = _auth(org)
    auth.metadata["portal_policy"] = {"tags": ["support", "support", "service"]}
    await reserver.reserve(auth, data)
    stash = data["metadata"][BILLING_FIELD]
    assert stash["hold_id"] != "forged" and stash["price_version"] == VERSION
    hold = await BillingState(valkey).hold(stash["hold_id"])
    assert hold is not None
    # 正文字节数 × 1 元 + 1000 token × 2 元（元 / 百万 token），字节数含 JSON 外壳
    expected = _prompt_bytes(data) + 2_000
    assert _prompt_bytes(data) > 1000
    assert (hold.amount_micros, hold.paid_micros, hold.tier) == (expected, expected, "standard")
    assert (hold.org_id, hold.call_id, hold.price_version) == (org, "call-1", VERSION)

    kwargs = {
        "litellm_call_id": "call-1",
        "litellm_params": {"metadata": data["metadata"]},
        "standard_logging_object": {
            "id": "r",
            "model_group": "chat",
            "status": "success",
            "metadata": {
                "user_api_key_auth_metadata": _auth(org).metadata,
                "usage_object": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        },
    }
    assert billing_stash(kwargs) == stash
    event = build_usage_event(kwargs)
    assert event is not None
    assert event.reservation is not None and event.reservation.tier == hold.tier
    assert event.reservation.created_ms == hold.created_ms
    assert event.reservation.billing_tags == hold.billing_tags == ("service", "support")
    assert (event.hold_id, event.price_version) == (stash["hold_id"], VERSION)


async def test_tier_and_default_output_cap(valkey: "redis.Redis") -> None:
    org = await _funded(valkey, 10_000)
    reserver = Reserver(valkey, refresh_s=0, default_max_output_tokens=500)
    data = _data(max_tokens=None)
    await reserver.reserve(_auth(org, "vip"), data)
    hold = await BillingState(valkey).hold(data["metadata"][BILLING_FIELD]["hold_id"])
    assert hold is not None
    # vip：字节数 × 0.5 元（向上取整）+ 500 token × 1 元
    assert hold.amount_micros == -(-_prompt_bytes(data) // 2) + 500


async def test_rejections(valkey: "redis.Redis") -> None:
    reserver = Reserver(valkey, refresh_s=0)
    poor = await _funded(valkey, 3_000)  # 预扣额约 3036 微元
    assert (await _rejected(reserver, _auth(poor), _data())).code == "402"
    frozen = await _funded(valkey, 10_000, status="frozen")
    assert (await _rejected(reserver, _auth(frozen), _data())).code == "403"
    unknown = str(uuid.uuid4())  # 副本尚未建立
    assert (await _rejected(reserver, _auth(unknown), _data())).code == "403"
    rich = await _funded(valkey, 10_000)
    missing = await _rejected(reserver, _auth(rich), _data(model="nope"))
    assert (missing.code, missing.type) == ("404", "model_not_found")
    gold = await _rejected(reserver, _auth(rich, "gold"), _data())
    assert gold.code == "404"
    # 被拒的请求不留下预扣，余额不变
    account = await BillingState(valkey).account(poor)
    assert account is not None and account["paid"] == 3_000


async def test_department_does_not_wait_for_cache_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow() -> None:
        await asyncio.sleep(60)

    reserver = Reserver()
    monkeypatch.setattr(reserver, "_price_snapshot", slow)
    auth = SimpleNamespace(metadata={"kind": "internal", "department_id": "d", "token_id": "t"})
    data = _data()
    data["metadata"][BILLING_FIELD] = {"price_version": 999}
    async with asyncio.timeout(2):
        await reserver.reserve(auth, data)
    assert BILLING_FIELD not in data["metadata"]


async def test_department_keys_are_not_reserved(valkey: "redis.Redis") -> None:
    reserver = Reserver(valkey, refresh_s=0)
    auth = SimpleNamespace(
        metadata={"kind": "internal", "token_id": "t", "department_id": "d"}, team_metadata={}
    )
    data = _data()
    data["metadata"][BILLING_FIELD] = {"hold_id": "forged", "price_version": 1}
    await reserver.reserve(auth, data)
    assert data["metadata"][BILLING_FIELD] == {"price_version": VERSION}
    event = build_usage_event(
        {
            "litellm_params": {"metadata": data["metadata"]},
            "standard_logging_object": {
                "id": "r1",
                "status": "success",
                "call_type": "arerank",
                "metadata": {"user_api_key_auth_metadata": auth.metadata},
            },
        }
    )
    assert event is not None and event.price_version == VERSION and event.hold_id is None


async def test_fail_closed_when_valkey_is_down() -> None:
    broken = redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    try:
        reserver = Reserver(broken, refresh_s=0)
        error = await _rejected(reserver, _auth(str(uuid.uuid4())), _data())
        assert (error.code, error.type) == ("503", "billing_unavailable")
        # 部门令牌查不到快照时仍放行
        internal = SimpleNamespace(metadata={"kind": "internal", "department_id": "d"})
        await reserver.reserve(internal, _data())
    finally:
        await broken.aclose()


async def test_billing_circuit_breaker(valkey: "redis.Redis") -> None:
    stream = f"test_breaker_{uuid.uuid4().hex[:8]}"
    try:
        await valkey.xgroup_create(stream, "g", id="0", mkstream=True)
        for _ in range(3):
            await valkey.xadd(stream, {"event": "{}"})
        org = await _funded(valkey, 10_000)
        reserver = Reserver(valkey, refresh_s=0, max_lag=2, stream=stream, group="g")
        error = await _rejected(reserver, _auth(org), _data())
        assert (error.code, error.type) == ("503", "billing_unavailable")
        await valkey.xreadgroup("g", "c", {stream: ">"}, count=3)
        await reserver.reserve(_auth(org), _data())
    finally:
        await valkey.delete(stream)


async def test_no_price_snapshot(valkey: "redis.Redis") -> None:
    await valkey.delete(CURRENT_KEY)
    org = await _funded(valkey, 10_000)
    error = await _rejected(Reserver(valkey, refresh_s=0), _auth(org), _data())
    assert error.code == "503"


async def test_failed_call_without_usage_releases_hold(valkey: "redis.Redis") -> None:
    org = await _funded(valkey, 10_000)
    reserver = Reserver(valkey, refresh_s=0)
    data = _data()
    await reserver.reserve(_auth(org), data)
    hold_id = data["metadata"][BILLING_FIELD]["hold_id"]
    kwargs = {
        "litellm_params": {"metadata": data["metadata"]},
        "standard_logging_object": {
            "status": "failure",
            "metadata": {"user_api_key_auth_metadata": _auth(org).metadata, "usage_object": {}},
        },
    }
    assert build_usage_event(kwargs) is None  # 没有用量就没有结算事件
    await reserver.release_unused(kwargs)
    state = BillingState(valkey)
    assert await state.hold(hold_id) is None
    account = await state.account(org)
    assert account is not None and account["paid"] == 10_000


async def test_plan_bucket_and_token_limit(valkey: "redis.Redis") -> None:
    reserver = Reserver(valkey, refresh_s=0)
    org, token = str(uuid.uuid4()), uuid.uuid4().hex
    bucket = {
        "id": uuid.uuid4().hex,
        "models": ["chat"],
        "unit": "requests",
        "limit": 1,
        "window": "lifetime",
        "exp": 4_102_444_800_000,  # 2100 年
    }
    state = BillingState(valkey)
    await state.resync(
        org,
        AccountState("active", 0, 3_000, 0, 0),
        plans=[bucket],
        token_limits={token: {"daily": 10_000_000}},
    )
    # 第一笔记在套餐上：余额不动，即使余额不够预扣
    first = _data()
    await reserver.reserve(_auth(org, token=token), first)
    hold = await state.hold(first["metadata"][BILLING_FIELD]["hold_id"])
    assert hold is not None and hold.plan_bucket_id == bucket["id"]
    # 次数用完：走余额，不够即 402
    assert (
        await _rejected(reserver, _auth(org, token=token), _data())
    ).type == "insufficient_quota"
    # 令牌限额不够：402 token_limit_exceeded
    await state.resync(
        org,
        AccountState("active", 0, 1_000_000, 0, 0),
        token_limits={token: {"total": 1_000}},
    )
    limited = await _rejected(reserver, _auth(org, token=token), _data())
    assert (limited.code, limited.type) == ("402", "token_limit_exceeded")


async def test_reserve_results_and_circuit_are_measured(valkey: "redis.Redis") -> None:
    from prometheus_client import REGISTRY

    def count(result: str) -> float:
        return REGISTRY.get_sample_value("gw_reserve_total", {"result": result}) or 0.0

    ok, poor_before, missing_before = (
        count("ok"),
        count("insufficient_quota"),
        count("model_not_found"),
    )
    reserver = Reserver(valkey, refresh_s=0)
    await reserver.reserve(_auth(await _funded(valkey, 10_000)), _data())
    await _rejected(reserver, _auth(await _funded(valkey, 3_000)), _data())
    await _rejected(reserver, _auth(await _funded(valkey, 10_000)), _data(model="nope"))
    # 部门令牌不经预扣，不计数
    await reserver.reserve(SimpleNamespace(metadata={"kind": "internal"}), _data())
    assert (count("ok"), count("insufficient_quota"), count("model_not_found")) == (
        ok + 1,
        poor_before + 1,
        missing_before + 1,
    )
    assert REGISTRY.get_sample_value("gw_price_snapshot_version") == VERSION
    assert REGISTRY.get_sample_value("gw_billing_circuit_open") == 0


def test_labeled_series_exist_before_first_event() -> None:
    """带标签的序列在导入时就以 0 存在：告警的 increase()/rate() 才能看到第一次拒绝或送审失败。"""
    from prometheus_client import REGISTRY

    from gateway_ext import metrics

    for result in metrics.RESERVE_RESULTS:
        assert REGISTRY.get_sample_value("gw_reserve_total", {"result": result}) is not None
    for stage in ("input", "output"):
        for outcome in ("pass", "blocked", "error"):
            labels = {"stage": stage, "outcome": outcome}
            assert REGISTRY.get_sample_value("gw_moderation_checks_total", labels) is not None


async def test_bundle_hold_and_replay_evidence(
    valkey: "redis.Redis", monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    from copy import deepcopy
    from unittest.mock import AsyncMock

    from gateway_ext import bundles
    from gw_contracts.bundles import BUNDLE_KEY, BundleEvidence, Stage
    from gw_domain.pricing import Usage

    org = await _funded(valkey, 10000)
    sell: dict[str, Any] = deepcopy(SELL)
    sell["tiers"]["standard"]["chat"]["per_request"] = 5000
    await publish(valkey, PriceSnapshot(version=VERSION, sell=sell))
    previous = await valkey.get(BUNDLE_KEY)
    try:
        await valkey.set(
            BUNDLE_KEY,
            json.dumps(
                {
                    "chat": dict(
                        version="1",
                        members=["a", "b"],
                        channels={},
                        combination="pipeline",
                        threshold_bps=-1500,
                        rollout=100,
                        audience="public",
                    )
                }
            ),
        )
        evidence = BundleEvidence(
            version="1",
            threshold_bps=-1500,
            combination="pipeline",
            stages=tuple(
                Stage(model=x, channel=x, usage=Usage(input_tokens=100), produced=True)
                for x in ("a", "b")
            ),
        )
        monkeypatch.setattr(bundles, "prepare", AsyncMock(side_effect=[TimeoutError, evidence]))
        reserver = Reserver(valkey, refresh_s=0)
        data = _data()
        with pytest.raises(TimeoutError):
            await reserver.reserve(_auth(org), data)
        state = BillingState(valkey)
        assert not await state.open_holds(org)
        await reserver.reserve(_auth(org), data)
        hold = await state.hold(data["metadata"][BILLING_FIELD]["hold_id"])
        assert hold and hold.amount_micros == 5000 and hold.bundle == evidence
        event = build_usage_event(
            {
                "litellm_call_id": "call-1",
                "litellm_params": {"metadata": data["metadata"]},
                "standard_logging_object": {
                    "id": "r",
                    "model_group": "chat",
                    "status": "success",
                    "metadata": {
                        "user_api_key_auth_metadata": _auth(org).metadata,
                        "usage_object": {"prompt_tokens": 10, "completion_tokens": 2},
                    },
                },
            }
        )
        assert event and event.reservation and event.reservation.bundle == evidence
    finally:
        if previous is not None:
            await valkey.set(BUNDLE_KEY, previous)
        else:
            await valkey.delete(BUNDLE_KEY)


async def test_environment_and_group_caps_derive_from_persisted_policy(
    valkey: "redis.Redis",
) -> None:
    import json

    org = await _funded(valkey, 50000)
    reserver = Reserver(valkey, refresh_s=0)
    auth = _auth(org)
    auth.metadata["portal_policy"] = {"environment": "test", "group_name": "one"}
    cap = json.dumps(
        {"cap": 1, "period": "daily", "version": 1, "rpm": 0, "tpm": 0, "webhook": False}
    )
    await valkey.set("gw:cm:rule:tag:" + org + ":env.test", cap)
    data = _data()
    data["metadata"]["environment"] = "prod"
    assert str((await _rejected(reserver, auth, data)).code) == "402"
    auth.metadata["portal_policy"]["environment"] = "prod"
    await valkey.set("gw:cm:rule:tag:" + org + ":app.one", cap)
    assert str((await _rejected(reserver, auth, _data())).code) == "402"
    auth.metadata["portal_policy"]["group_name"] = "two"
    data = _data()
    await reserver.reserve(auth, data)
    hold = await BillingState(valkey).hold(data["metadata"][BILLING_FIELD]["hold_id"])
    assert hold and hold.billing_tags == ("app.two", "env.prod")


async def test_customer_publication_required_before_any_hold(valkey: "redis.Redis") -> None:
    from gw_contracts.publication import CATALOG, PUBLICATION_KEY, Publication

    previous = await valkey.get(PUBLICATION_KEY)
    org = await _funded(valkey, 10000)
    customer = _auth(org, "standard")
    reserver = Reserver(valkey, require_publication=True)
    try:
        await valkey.delete(PUBLICATION_KEY)
        assert (await _rejected(reserver, customer, _data())).code == "503"
        for snapshot in ({}, {"chat": Publication(audience="preview", rollout=100)}):
            await valkey.set(PUBLICATION_KEY, CATALOG.dump_json(snapshot))
            data = _data()
            error = await _rejected(reserver, customer, data)
            assert error.code == "404" and BILLING_FIELD not in data["metadata"]
        active = Publication(audience="customers", rollout=100)
        await valkey.set(PUBLICATION_KEY, CATALOG.dump_json({"chat": active}))
        data = _data()
        await reserver.reserve(customer, data)
        assert data["metadata"][BILLING_FIELD]["hold_id"]
        await valkey.set(PUBLICATION_KEY, "{}")
        assert (await _rejected(reserver, customer, _data())).code == "404"
    finally:
        if previous is None:
            await valkey.delete(PUBLICATION_KEY)
        else:
            await valkey.set(PUBLICATION_KEY, previous)


def test_publication_respects_audience_and_consistent_rollout() -> None:
    from gw_contracts.publication import Publication

    assert Publication(audience="public", rollout=100).allows("chat", None)
    assert not Publication(audience="customers", rollout=100).allows("chat", None)
    policy = Publication(audience="public", rollout=50)
    assert not policy.allows("chat", None)
    population = [str(i) for i in range(40)]
    chosen = [org for org in population if policy.allows("chat", org)]
    assert 0 < len(chosen) < len(population)
    assert all(policy.allows("chat", org) for org in chosen)


async def test_team_budget_is_shared_across_members_and_new_keys(valkey: "redis.Redis") -> None:
    org, team, first, second = [str(uuid.uuid4()) for _ in range(4)]
    state = BillingState(valkey)
    reserver = Reserver(valkey, refresh_s=0)
    amount = _prompt_bytes(_data()) + 2000
    rule = dict(
        is_team=True,
        cap=amount,
        version=1,
        spent=0,
        period="monthly",
        field="current",
        webhook=False,
        rpm=0,
        tpm=0,
        reset=0,
    )
    customer = {"members": {first: team, second: team}, "rules": {team: rule}}
    account = AccountState("active", 0, 100_000, 0, 0)
    await state.resync(org, account, customer=customer)

    def key(member: str) -> SimpleNamespace:
        auth = _auth(org, token=str(uuid.uuid4()))
        auth.metadata["member_id"] = member
        return auth

    async def call(member: str) -> str:
        data = _data(metadata={"budget_team_id": str(uuid.uuid4()), "tags": ["free"]})
        try:
            await reserver.reserve(key(member), data)
        except ProxyException as exc:
            return str(exc.type)
        meta = data["metadata"][BILLING_FIELD]
        assert meta["reservation"]["budget_team_id"] == team
        hold = await state.hold(meta["hold_id"])
        assert hold and hold.budget_team_id == team
        return "ok"

    results = await asyncio.gather(*(call(m) for m in [first, second] * 5))
    assert results.count("ok") == 1 and results.count("customer_budget_exceeded") == 9
    assert await call(second) == "customer_budget_exceeded"
    assert await call(str(uuid.uuid4())) == "customer_unattributed"
    for hold_id in await state.open_holds(org):
        await state.release(org, hold_id)
    rule["tpm"] = 1
    await state.resync(org, account, customer=customer)
    assert await call(first) == "customer_rate_exceeded"


async def test_product_gate_precedes_plans_and_scopes_discovery(valkey: "redis.Redis") -> None:
    from gateway_ext.publication import member_products

    org, member = str(uuid.uuid4()), str(uuid.uuid4())
    state = BillingState(valkey)
    reserver = Reserver(valkey, refresh_s=0)
    account = AccountState("active", 0, 100_000, 0, 0)
    bucket = dict(
        id=uuid.uuid4().hex,
        models=["*"],
        unit="requests",
        limit=1,
        window="lifetime",
        exp=4_102_444_800_000,
    )
    auth = _auth(org)
    auth.metadata["member_id"] = member
    for products in ({}, {"other": True}, {"chat": True}):
        await state.resync(
            org,
            account,
            plans=[bucket],
            customer={
                "members": {member: ""},
                "products": {member: products},
            },
        )
        assert await member_products(valkey, org, member) == set(products)
        assert await member_products(valkey, org, "unknown") == set()
        if "chat" not in products:
            error = await _rejected(reserver, auth, _data())
            assert error.type == "product_not_allowed"
            assert not await state.open_holds(org)
    data = _data()
    await reserver.reserve(auth, data)
    hold = await state.hold(data["metadata"][BILLING_FIELD]["hold_id"])
    assert hold and hold.plan_bucket_id == bucket["id"]
    await state.resync(org, account, customer={"members": {member: ""}})
    assert await member_products(valkey, org, member) is None
    assert not await valkey.exists("gw:cm:products:" + org)


async def test_multi_key_point_cap_is_atomic_and_does_not_charge_cash(
    valkey: "redis.Redis",
) -> None:
    org, team, first, second = [str(uuid.uuid4()) for _ in range(4)]
    state = BillingState(valkey)
    reserver = Reserver(valkey, refresh_s=0)
    customer = {
        "members": {first: team, second: team},
        "rules": {
            team: dict(
                is_team=True,
                cap=0,
                point_cap=30,
                version=1,
                spent=0,
                period="monthly",
                field="current",
                webhook=False,
                rpm=0,
                tpm=0,
                reset=0,
            )
        },
    }
    points = dict(
        enabled=True,
        frozen=False,
        fallback="points_cash",
        addon_first=False,
        rpm=0,
        concurrency=0,
        lots=[
            dict(
                id="paid",
                models=["chat"],
                source="paid",
                start=1,
                exp=4_102_444_800_000,
                unit="points",
                available=500,
            )
        ],
    )
    await state.resync(
        org, AccountState("active", 0, 100_000, 0, 0), customer=customer, points=points
    )

    async def call(member: str) -> str:
        auth = _auth(org, token=str(uuid.uuid4()))
        auth.metadata["member_id"] = member
        try:
            await reserver.reserve(auth, _data())
        except ProxyException as exc:
            return str(exc.type)
        return "ok"

    results = await asyncio.gather(*(call(m) for m in [first, second] * 5))
    assert results.count("ok") == 1 and results.count("point_budget_exceeded") == 9
    (hold_id,) = await state.open_holds(org)
    assert await valkey.hget("gw:lots:" + org, "paid") == b"470"
    account = await state.account(org)
    assert account and account["paid"] == 100_000
    assert await state.release(org, hold_id)
    assert await valkey.hget("gw:lots:" + org, "paid") == b"500"
    assert await call(second) == "ok"
