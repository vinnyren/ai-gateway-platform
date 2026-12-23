"""锁定版 LiteLLM 离线契约。拦截 HTTP 传输，无上游、Valkey 或代理服务依赖。"""

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import litellm
import pytest
from fastapi import Depends, FastAPI, Request
from litellm.proxy._types import ProxyException
from litellm.router import Router

from gateway_ext import routing
from gateway_ext.billing import Reserver, _prompt_bytes
from gateway_ext.hooks import GatewayHooks
from gateway_ext.moderation import ModerationGate, request_text
from gw_contracts.billing_state import ReserveResult
from gw_contracts.price_snapshot import PriceSnapshot

RANK = {"model": "sample", "query": "问题", "documents": ["甲", "乙"], "top_n": 1}
AUTH = SimpleNamespace(
    metadata={"kind": "customer", "token_id": "token1", "gw_customer_org_id": "org"}
)


def _router(*infos: dict[str, Any]) -> Any:
    registry = Mock()
    registry.deployments.return_value = [{"model_info": info} for info in infos]
    return Mock(registry=Mock(return_value=registry))


@pytest.mark.parametrize("path", ["/rank", "/v1/rank"])
async def test_rank_alias_keeps_auth_and_body(path: str) -> None:
    seen = []

    async def auth(request: Request) -> None:
        seen.append(request.scope["path"])

    async def endpoint(request: Request) -> dict[str, Any]:
        return dict(await request.json())

    app = FastAPI()
    app.include_router(routing.rank_aliases(endpoint), dependencies=[Depends(auth)])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://local"
    ) as c:
        result = await c.post(path, json=RANK)
    assert result.json() == RANK
    assert seen == [path.replace("/rank", "/rerank")]


@pytest.mark.parametrize(
    ("kind", "call", "body"),
    [
        ("small_chat", "rerank", RANK),
        ("embedding", "completion", {"messages": []}),
        ("rerank", "aembedding", {"input": "hi"}),
        ("rerank", "rerank", RANK | {"query": ""}),
        ("rerank", "rerank", RANK | {"top_n": 3}),
        ("rerank", "rerank", RANK | {"documents": ["one", "two", "three"]}),
        ("rerank", "rerank", RANK | {"documents": [{"x": "unreviewed"}]}),
        ("rerank", "rerank", RANK | {"fallbacks": ["other"]}),
        ("rerank", "rerank", RANK | {"extra_body": {"documents": ["other"]}}),
        ("embedding", "aembedding", {"input": "hi", "extra_body": {"dimensions": 23}}),
        (
            "embedding",
            "aembedding",
            {"input": "hi", "dimensions": 999, "model_info": {"gw_dimensions": 999}},
        ),
        ("embedding", "aembedding", {"input": [2655, 234]}),
    ],
)
async def test_reject_before_moderation_and_billing(
    kind: str, call: str, body: dict[str, Any]
) -> None:
    moderation, reserver = AsyncMock(), AsyncMock()
    hooks = GatewayHooks(moderation=moderation, reserver=reserver)
    hooks.proxy = SimpleNamespace(
        llm_router=_router({"gw_model_kind": kind, "gw_dimensions": 2, "gw_max_documents": 2})
    )
    with pytest.raises(ProxyException) as caught:
        await hooks.async_pre_call_hook(AUTH, None, {"model": "sample", **body}, call)
    assert caught.value.code == "400"
    moderation.check_input.assert_not_awaited()
    reserver.reserve.assert_not_awaited()


def test_context_window_and_staggered_deployments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routing, "count_tokens", lambda *args, **kwargs: 3)
    group = _router(
        {"gw_model_kind": "small_chat", "gw_context_tokens": 10},
        {"gw_model_kind": "small_chat", "gw_context_tokens": 4},
    )
    body = {"model": "sample", "messages": [{"role": "user", "content": "hello"}]}
    assert not routing.check_request(group, body | {"max_tokens": 1}, "acompletion")
    with pytest.raises(ProxyException) as caught:
        routing.check_request(group, body | {"max_tokens": 2}, "acompletion")
    assert caught.value.type == "context_length_exceeded"
    mixed = _router({"gw_model_kind": "embedding"}, {"gw_model_kind": "rerank"})
    with pytest.raises(ProxyException) as caught:
        routing.check_request(mixed, RANK.copy(), "rerank")
    assert caught.value.code == "503"


@pytest.mark.parametrize(
    ("call", "body"), [("rerank", RANK), ("aembedding", {"model": "sample", "input": ["甲", "乙"]})]
)
async def test_retrieval_hold_includes_full_input_and_fee_without_chat_output(
    call: str, body: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sell = {
        "tiers": {
            "standard": {
                "sample": {
                    "currency": "CNY",
                    "input": 1000000,
                    "output": 10000000,
                    "per_request": 123,
                }
            }
        }
    }
    reserver = Reserver()
    state = AsyncMock()
    state.reserve_with_team.return_value = (ReserveResult.OK, None)
    monkeypatch.setattr(reserver, "_billing", lambda: state)
    monkeypatch.setattr(reserver, "_backlog_ok", AsyncMock(return_value=True))
    monkeypatch.setattr(
        reserver, "_price_snapshot", AsyncMock(return_value=PriceSnapshot(version=5, sell=sell))
    )
    hooks = GatewayHooks(reserver=reserver, moderation=ModerationGate(enabled=False))
    result = await hooks.async_pre_call_hook(AUTH, None, body.copy(), call)
    hold = state.reserve_with_team.await_args.args[0]
    assert hold.amount_micros == _prompt_bytes(body) + 123
    assert hold.est_tokens == _prompt_bytes(body)
    assert result["metadata"]["gw_billing"]["hold_id"] == hold.hold_id
    assert "甲\n乙" in request_text(body)
    if call == "rerank":
        assert _prompt_bytes(body) == len(
            json.dumps({"query": "问题", "documents": ["甲", "乙"]}, ensure_ascii=False).encode()
        )


@pytest.mark.parametrize(
    ("mode", "upstream", "expected"),
    [("rerank", "hosted_vllm/bge-reranker", 5), ("embedding", "openai/text-embedding-3-small", 7)],
)
async def test_pinned_router_forwards_and_meters(
    mode: str, upstream: str, expected: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    async def send(
        client: httpx.AsyncClient, request: httpx.Request, *args: Any, **kwargs: Any
    ) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content)))
        result = (
            {"results": [{"index": 0, "relevance_score": 0.6}], "usage": {"total_tokens": 5}}
            if mode == "rerank"
            else {
                "model": "text-embedding-3-small",
                "object": "list",
                "data": [{"index": 0, "embedding": [0.1, 0.2], "object": "embedding"}],
                "usage": {"prompt_tokens": 7, "total_tokens": 7},
            }
        )
        return httpx.Response(200, request=request, json=result)

    usage, content = AsyncMock(), AsyncMock()
    done = asyncio.Event()
    content.publish.side_effect = lambda *_: done.set()
    hooks = GatewayHooks(publisher=usage, content_publisher=content)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(litellm, "callbacks", [hooks])
    monkeypatch.setattr(litellm, "_async_success_callback", [hooks])
    monkeypatch.setattr(litellm, "success_callback", [])
    monkeypatch.setenv("DISABLE_AIOHTTP_TRANSPORT", "true")
    deployment = {
        "model_name": "sample",
        "litellm_params": {
            "model": upstream,
            "api_key": "fake",
            "api_base": "https://example.invalid/v1",
            "max_retries": 0,
            "timeout": 15,
            "weight": 1,
            "order": 1,
        },
        "model_info": {"id": "channel-id", "mode": mode, "gw_model_kind": mode, "gw_dimensions": 2},
    }
    router = Router(model_list=[deployment], enable_pre_call_checks=True, num_retries=0)
    hooks.proxy = SimpleNamespace(llm_router=router)
    meta = {"token_id": "token1", "department_id": "department1", "kind": "internal"}
    request: dict[str, Any] = (
        RANK.copy() if mode == "rerank" else {"model": "sample", "input": "向量"}
    )
    request["metadata"] = {"user_api_key_auth_metadata": meta}
    await hooks.async_pre_call_hook(SimpleNamespace(metadata=meta), None, request, mode)
    await getattr(router, "a" + mode)(**request)
    await asyncio.wait_for(done.wait(), timeout=3)
    assert len(calls) == 1
    assert calls[0][0] == ("/v1/rerank" if mode == "rerank" else "/v1/embeddings")
    if mode == "rerank":
        assert calls[0][1]["documents"] == RANK["documents"]
        assert content.publish.await_args.args[0].request["documents"] == RANK["documents"]
    else:
        assert calls[0][1]["dimensions"] == 2
    usage.publish.assert_awaited_once()
    event = usage.publish.await_args.args[0]
    assert (event.model, event.channel_id, event.usage.input_tokens, event.usage.output_tokens) == (
        "sample",
        "channel-id",
        expected,
        0,
    )


@pytest.mark.parametrize(("status", "callback"), [(200, False), (503, False), (200, True)])
async def test_rerank_http_terminal_when_router_only_reports_attempts(
    status: int, callback: bool
) -> None:
    from gateway_ext.http_contract import InferenceContract
    from gw_contracts.request_trace import RequestTrace

    events: list[RequestTrace] = []
    app = FastAPI()
    app.add_middleware(InferenceContract)
    hooks = GatewayHooks(
        reserver=AsyncMock(),
        trace_publisher=events.append,
        moderation=ModerationGate(enabled=False),
    )

    @app.post("/v1/rerank", status_code=status)
    async def rerank(request: Request) -> dict[str, Any]:
        data = await request.json()
        await hooks.async_pre_call_hook(AUTH, None, data, "rerank")
        trace = hooks.trace.get()
        assert trace
        trace.deploy({"model_info": {"id": "rank-channel"}, "model": "sample"})
        trace.end_attempt("" if status == 200 else "error")
        result = {"results": [{"index": 1, "relevance_score": 0.85}]}
        if callback:
            await hooks.async_post_call_success_hook(data, AUTH, result)
        return result

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post("/v1/rerank", json={**RANK, "litellm_call_id": "rank-one"})
    assert response.status_code == status
    assert [e.kind for e in events] == ["attempt", "request"]
    assert all(
        e.call_id == "rank-one" and e.request_id == response.headers["x-request-id"] for e in events
    )
    assert events[-1].succeeded is (status == 200)
