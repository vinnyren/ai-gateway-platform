"""同一公开别名三条部署，真实 Router 和回调，HTTP 传输全部离线。"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import litellm
import pytest
from litellm.router import Router

from gateway_ext import cost_routing
from gateway_ext.hooks import GatewayHooks
from gw_contracts.cost_routing import CostDecision
from gw_contracts.request_trace import RequestTrace


async def test_quality_filter_before_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    channels = {"quality-low": (1, 45), "cost-low": (2, 80), "cost-high": (4, 95)}
    calls: list[str] = []
    traces: list[RequestTrace] = []
    hooks = GatewayHooks(
        trace_publisher=traces.append,
        publisher=AsyncMock(),
        content_publisher=AsyncMock(),
        reserver=AsyncMock(),
    )

    async def send(_: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(
            200,
            request=request,
            json={
                "id": "chatcmpl-local",
                "created": 12345,
                "object": "chat.completion",
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hello"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    capture = AsyncMock()
    monkeypatch.setattr(cost_routing, "record", capture)
    monkeypatch.setattr(cost_routing, "count_tokens", lambda *args, **kwargs: 5)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    for attr in (
        "success_callback",
        "failure_callback",
        "_async_success_callback",
        "_async_failure_callback",
    ):
        monkeypatch.setattr(litellm, attr, [])
    monkeypatch.setattr(litellm, "callbacks", [hooks])
    monkeypatch.setenv("DISABLE_AIOHTTP_TRANSPORT", "true")
    router = Router(
        model_list=[
            {
                "model_name": "chat",
                "model_info": {"id": name, "gw_model_kind": "large_chat"},
                "litellm_params": {
                    "model": "openai/gpt-4o-mini",
                    "api_key": "fake",
                    "max_retries": 0,
                    "api_base": f"https://{name}.invalid/v1",
                    "input_cost_per_token": rate / 1_000_000,
                    "output_cost_per_token": rate / 1_000_000,
                },
            }
            for name, (rate, _) in channels.items()
        ],
        routing_strategy="cost-based-routing",
        routing_strategy_args={
            "gw_cost": {
                "floor": 75,
                "channels": [
                    {"channel": name, "quality": quality} for name, (_, quality) in channels.items()
                ],
            }
        },
        num_retries=0,
    )
    auth = SimpleNamespace(metadata={"kind": "internal", "department_id": "d", "token_id": "t"})
    hooks.proxy = SimpleNamespace(llm_router=router)
    data: dict[str, Any] = {
        "model": "chat",
        "max_tokens": 15,
        "messages": [{"role": "user", "content": "hey"}],
    }
    await hooks.async_pre_call_hook(auth, None, data, "acompletion")
    response = await router.acompletion(**data)
    await hooks.async_post_call_success_hook(data, auth, response)
    assert calls == ["cost-low.invalid"]
    assert capture.await_args is not None
    snapshot: CostDecision = capture.await_args.args[1]
    assert snapshot.chosen == "cost-low"
    assert capture.await_args.args[0] == traces[0].request_id
    rows = {r.channel: r for r in snapshot.candidates}
    assert rows["quality-low"].excluded == "quality"
    assert rows["cost-low"].score_micros == pytest.approx(40)
    assert "fake" not in snapshot.model_dump_json()


async def test_live_failures_adjust_ranking_and_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import uuid

    import redis.asyncio as redis

    from gw_contracts.cost_routing import CostPlan

    url = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not url:
        pytest.skip("需要独立 Valkey")
    cache = redis.from_url(url)
    monkeypatch.setenv("GATEWAY_VALKEY_URL", url)
    monkeypatch.setattr(cost_routing, "_shared_client", lambda: cache)
    now = [59]
    monkeypatch.setattr(cost_routing, "time", SimpleNamespace(time=lambda: now[0]))
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    items = [
        {
            "model_info": {"id": channel},
            "litellm_params": {"input_cost_per_token": price / 1e6, "output_cost_per_token": 0},
        }
        for channel, price in ((first, 1), (second, 1.4))
    ]
    cost = cost_routing.CostFilter(
        CostPlan.model_validate(
            {
                "live_retry": True,
                "channels": [{"channel": first, "quality": 80, "retry_percent": 10}],
            }
        ),
        1,
        0,
    )
    try:
        assert cost.choose("chat", items, set()).chosen == first
        for i in range(9):
            cost.start(items[0])
            await cost.finish(TimeoutError() if i < 6 else None)
            await cost.finish()  # 重复回调不增加分母
        cost.start(items[0])
        await cost.finish(ValueError())  # 非重试故障不计入
        now[0] = 61
        await cost.refresh(items)
        cold = cost.choose("chat", items, set())
        assert cold.chosen == first and cold.candidates[0].retry_percent == 10
        cost.start(items[0])
        await cost.finish()
        await cost.refresh(items)
        hot = cost.choose("chat", items, set())
        assert hot.chosen == second and hot.candidates[0].retry_percent == 60
        assert hot.candidates[0].live_samples == 10
        now[0] = 121
        await cost.refresh(items)
        assert cost.choose("chat", items, set()).chosen == first
        assert 0 < await cache.ttl(f"gw:route:sample:{first}:0") <= 180
    finally:
        await cache.aclose()


def test_rule_priority_budget_shadow_canary_and_loss_of_eligible_channel() -> None:
    from gw_contracts.cost_routing import CostPlan

    plan = CostPlan.model_validate(
        {
            "rules": [
                {
                    "priority": 40,
                    "model": "chat",
                    "targets": ["fast"],
                    "rollout": 100,
                    "action": "prefer",
                },
                {
                    "priority": 80,
                    "model": "chat",
                    "targets": ["cheap"],
                    "rollout": 20,
                    "min_inputs": 100,
                    "remaining_below": 20,
                    "action": "restrict",
                },
            ]
        }
    )
    items = [
        {"model_info": {"id": channel}, "litellm_params": {"input_cost_per_token": rate / 1e6}}
        for channel, rate in (("cheap", 2), ("fast", 3), ("default", 1))
    ]
    cost = cost_routing.CostFilter(plan, 100, 0)
    cost.cohort = 12
    assert cost.choose("chat", items, set()).chosen == "fast"
    cost.remaining = 20
    assert cost.choose("chat", items, set()).rule_priority == 40
    cost.remaining = 19
    applied = cost.choose("chat", items, set())
    assert applied.rule_priority == 80
    assert applied.chosen == applied.projected == "cheap"
    assert applied.candidates[2].excluded == "rule"
    assert cost.choose("chat", items[1:], set()).chosen is None
    cost.cohort = 20
    shadow = cost.choose("chat", items, set())
    assert shadow.rule_mode == "shadow"
    assert shadow.chosen == "fast" and shadow.projected == "cheap"
    assert shadow.rule_priority == 80  # 影子仍记录，但不能遮蔽已经发布的 40 号规则
    cost.inputs = 99
    assert cost.choose("chat", items, set()).chosen == "fast"
    assert cost.choose("chat", items[2:], set()).chosen == "default"
    assert cost.choose("other", items, set()).rule_priority is None


def test_trusted_tags_profile_cost_and_exploration() -> None:
    settings = {
        "routing_strategy": "cost-based-routing",
        "routing_strategy_args": {
            "gw_cost": {
                "floor": 55,
                "profile": "balanced",
                "explore": 10,
                "premium": 15,
                "channels": [
                    {"channel": ch, "quality": q}
                    for ch, q in [("fast", 95), ("cheap", 60), ("other", 50), ("premium", 100)]
                ],
                "rules": [
                    {
                        "priority": 10,
                        "model": "chat",
                        "targets": ["cheap", "fast", "premium"],
                        "action": "restrict",
                        "tags": ["cn", "legal"],
                        "rollout": 100,
                        "profile": "economy",
                        "max_cost_micros": 120,
                    }
                ],
            }
        },
    }
    router = SimpleNamespace(settings=lambda: SimpleNamespace(as_dict=lambda: settings))
    deployments = [
        {
            "model_info": {"id": channel},
            "litellm_params": {"input_cost_per_token": 0, "output_cost_per_token": price / 1e6},
        }
        for channel, price in [("cheap", 100), ("fast", 110), ("other", 90), ("premium", 210)]
    ]
    data = {"model": "chat", "tags": ["cn", "legal"]}
    regular = cost_routing.CostFilter.begin(router, data, 1)
    assert regular
    regular.experiment = 50
    choice = regular.choose("chat", deployments, set())
    assert choice.chosen == "fast" and choice.rule_priority is None
    auth = SimpleNamespace(metadata={"portal_policy": {"tags": ["legal", "cn", "pi"]}})
    scoped = cost_routing.CostFilter.begin(router, data, 1, auth)
    assert scoped
    scoped.experiment = 10
    decision = scoped.choose("chat", deployments, set())
    assert decision.chosen == "cheap" and decision.profile == "economy"
    assert decision.candidates[-1].excluded == "cost_cap"
    assert decision.candidates[2].excluded == "quality"
    scoped.experiment = 0
    alt = scoped.choose("chat", deployments, set())
    assert alt.exploring and alt.chosen == "fast"
    assert not scoped.choose("chat", deployments, {"fast"}).exploring
    assert scoped.choose("chat", deployments[2:], set()).chosen is None
    regular.plan = regular.plan.model_copy(update={"profile": "quality"})
    assert regular.choose("chat", deployments, set()).chosen == "premium"
