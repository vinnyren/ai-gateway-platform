import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import litellm
import pytest
from litellm.router import Router

from gateway_ext.hooks import GatewayHooks
from gw_contracts.request_trace import RequestTrace


@pytest.mark.parametrize(
    ("department", "stage", "sample", "expected"),
    [
        ("test", "group", 99, "text-embedding-3-large"),
        ("other", "group", 0, "text-embedding-3-small"),
        ("other", "canary", 4, "text-embedding-3-large"),
        ("other", "canary", 5, "text-embedding-3-small"),
        ("test", "rollback", 0, "text-embedding-3-small"),
    ],
)
async def test_pinned_router_uses_only_server_assigned_release(
    monkeypatch: pytest.MonkeyPatch, department: str, stage: str, sample: int, expected: str
) -> None:
    sent = []
    traces: list[RequestTrace] = []
    hooks = GatewayHooks(
        trace_publisher=traces.append,
        reserver=AsyncMock(),
        publisher=AsyncMock(),
        content_publisher=AsyncMock(),
    )

    async def send(_: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        sent.append(json.loads(request.content)["model"])
        return httpx.Response(
            200,
            request=request,
            json={
                "model": expected,
                "object": "list",
                "data": [{"index": 0, "embedding": [0.1, 0.2], "object": "embedding"}],
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    # Router 会向全局回调集合追加监听器。隔离同一进程内其他用例的异步发布器。
    for attr in (
        "success_callback",
        "failure_callback",
        "_async_success_callback",
        "_async_failure_callback",
    ):
        monkeypatch.setattr(litellm, attr, [])
    monkeypatch.setattr(litellm, "callbacks", [hooks])
    monkeypatch.setenv("DISABLE_AIOHTTP_TRANSPORT", "true")
    monkeypatch.setattr("gateway_ext.release_routing.randbelow", lambda _: sample)
    router = Router(
        model_list=[
            {
                "model_name": "alias",
                "litellm_params": {
                    "api_base": "https://example.invalid/v1",
                    "api_key": "fake",
                    "timeout": 2,
                    "max_retries": 0,
                    "model": "openai/text-embedding-3-small",
                },
                "model_info": {
                    "id": "chan",
                    "mode": "embedding",
                    "gw_model_kind": "embedding",
                    "gw_release": {
                        "candidate": "openai/text-embedding-3-large",
                        "stage": stage,
                        "percent": 5,
                        "test_group": "department:test",
                    },
                },
            }
        ],
        enable_pre_call_checks=True,
        num_retries=0,
    )
    hooks.proxy = SimpleNamespace(llm_router=router)
    data: dict[str, Any] = {"model": "alias", "input": "x", "metadata": {"department_id": "test"}}
    auth = SimpleNamespace(
        metadata={"kind": "internal", "department_id": department, "token_id": "token"}
    )
    await hooks.async_pre_call_hook(auth, None, data, "aembedding")
    response = await router.aembedding(**data)
    await hooks.async_post_call_success_hook(data, auth, response)
    assert sent == [expected]
    assert traces[0].channel_id == "chan" and traces[0].upstream_version == "openai/" + expected
