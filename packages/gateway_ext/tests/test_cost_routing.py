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


async def test_quality_filter_before_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    channels = {"quality-low": (1, 45), "cost-low": (2, 80), "cost-high": (4, 95)}
    calls, traces = [], []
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
    snapshot: CostDecision = capture.await_args.args[1]
    assert snapshot.chosen == "cost-low"
    assert capture.await_args.args[0] == traces[0].request_id
    rows = {r.channel: r for r in snapshot.candidates}
    assert rows["quality-low"].excluded == "quality"
    assert rows["cost-low"].score_micros == pytest.approx(40)
    assert "fake" not in snapshot.model_dump_json()
