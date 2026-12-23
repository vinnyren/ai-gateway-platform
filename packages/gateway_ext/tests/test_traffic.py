"""不访问供应商。真实 ASGI、锁定版适配器及独立 Valkey。"""

import asyncio
import os
import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import redis.asyncio as redis
from fastapi import FastAPI, Request
from litellm import ModelResponse
from litellm.llms.anthropic.messages.adapters.transformation import LiteLLMAnthropicMessagesAdapter
from litellm.proxy._types import ProxyException
from litellm.types.utils import ModelResponseStream
from starlette.responses import JSONResponse, StreamingResponse

from gateway_ext import circuit, traffic
from gateway_ext.attempts import AttemptWindow
from gateway_ext.hooks import GatewayHooks
from gateway_ext.http_contract import InferenceContract, current
from gateway_ext.moderation import ModerationGate
from gw_contracts.admission import AdmissionLimits, EndpointVersion
from gw_contracts.events import normalize_usage
from gw_contracts.governance import CIRCUIT_HOLDS
from gw_contracts.inference import normalize_chat


class Failure(Exception):
    def __init__(self, status: int):
        self.status_code = status
        self.body = {
            "error": {
                "code": "overloaded",
                "type": "api_error",
                "message": "private",
                "param": "secret",
            }
        }
        self.response = httpx.Response(
            status,
            headers={
                "retry-after": "4",
                "x-ratelimit-remaining-tokens": "0",
                "x-api-key": "password",
            },
        )


async def test_half_open_probe_competes_and_stale_success_cannot_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not os.getenv("WORKER_TEST_VALKEY_URL"):
        pytest.skip("需要独立 Valkey")
    client = redis.from_url(os.environ["WORKER_TEST_VALKEY_URL"])
    monkeypatch.setattr(circuit, "_shared_client", lambda: client)
    channel = uuid.uuid4().hex
    key = circuit._key(channel)
    try:
        first, second, slow = (circuit.Circuit(2, 50, 10, 5) for _ in range(3))
        await slow.start(channel)
        await first.start(channel)
        await first.finish(False)
        await first.start(channel)
        await first.finish(True)
        await slow.finish(False)
        row = (await circuit.status([channel]))[channel]
        assert (row["state"], row["failures"], row["samples"]) == ("open", 1, 2)
        assert await second.available([channel, "other"]) == {"other"}
        with pytest.raises(ProxyException):
            await second.start(channel)
        await client.hset(key, "until", "1")
        assert (await circuit.status([channel]))[channel]["state"] == "half_open"
        outcomes = await asyncio.gather(
            first.start(channel), second.start(channel), return_exceptions=True
        )
        assert sum(isinstance(item, ProxyException) for item in outcomes) == 1
        assert (await circuit.status([channel]))[channel]["state"] == "probing"
        await first.finish(True)
        await second.finish(True)
        assert (await circuit.status([channel]))[channel]["state"] == "open"
        await client.hset(key, "until", "1")
        await first.start(channel)
        await first.finish(False)
        row = (await circuit.status([channel]))[channel]
        assert row["state"] == "closed" and row["samples"] == 0
        assert row["opened"] and row["probed"] and row["recovered"]
        assert not await client.hexists(key, "relapsed")
        for _ in range(2):
            await first.start(channel)
            await first.finish(True)
        assert await second.available([channel, "other"]) == {"other"}
        opened = (await circuit.status([channel]))[channel]["opened"]
        assert int(await client.hget(key, "relapsed") or 0) == opened
        await client.hset(key, "until", "1")
        assert (await circuit.status([channel]))[channel]["state"] == "manual"
        assert int(await client.hget(CIRCUIT_HOLDS, channel) or 0) == opened
        assert await client.ttl(key) == -1
        with pytest.raises(ProxyException):
            await second.start(channel)
        assert not await first.available([channel])
    finally:
        await client.hdel(CIRCUIT_HOLDS, channel)
        await client.delete(key)
        await client.aclose()


def test_pinned_messages_adapter_maps_tools_multimodal_stop_usage_and_stream() -> None:
    adapter: Any = LiteLLMAnthropicMessagesAdapter()
    data: dict[str, Any] = {
        "model": "openai/gpt-4o-mini",
        "system": "system prompt",
        "stop_sequences": ["END"],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "天气"},
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/png", "data": "YWJj"},
                    },
                ],
            }
        ],
        "tools": [{"name": "weather", "input_schema": {"type": "object", "properties": {}}}],
        "tool_choice": {"type": "tool", "name": "weather"},
    }
    normalize_chat(data, "messages", 128)
    mapped, _ = adapter.translate_anthropic_to_openai(data, custom_llm_provider="openai")
    assert mapped["messages"][0]["role"] == "system"
    assert mapped["messages"][1]["content"][1]["image_url"]["url"] == "data:image/png;base64,YWJj"
    assert mapped["tools"][0]["function"]["name"] == "weather"
    assert mapped["tool_choice"]["function"]["name"] == "weather"
    assert mapped["stop"] == ["END"] and mapped["max_tokens"] == 128
    response = ModelResponse(
        model="openai/gpt-4o-mini",
        choices=[
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tool_1",
                            "type": "function",
                            "function": {"name": "weather", "arguments": "{}"},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        usage={"prompt_tokens": 14, "completion_tokens": 5},
    )
    result = adapter.translate_openai_response_to_anthropic(response)
    assert result["stop_reason"] == "tool_use"
    assert result["content"][0]["name"] == "weather"
    assert result["usage"]["output_tokens"] == 5
    stream = ModelResponseStream.model_validate(
        {"choices": [{"index": 0, "delta": {"content": "天气"}}]}
    )
    event = adapter.translate_streaming_openai_response_to_anthropic(stream, 0)
    assert event["delta"]["text"] == "天气"
    usage = normalize_usage({"input_tokens": 15, "output_tokens": 3, "cache_read_input_tokens": 12})
    assert usage.input_tokens == 15 and usage.output_tokens == 3 and usage.cache_read_tokens == 12


@pytest.mark.parametrize(
    "changes",
    [
        {"temperature": 1.1},
        {"stop_sequences": [False]},
        {"system": [{"type": "image"}]},
        {"response_format": {"type": "json_object"}},
        {"tool_choice": {"type": "tool", "name": "x"}},
        {"extra_body": {"stop_sequences": []}},
        {"drop_params": True},
    ],
)
def test_reject_malformed_anthropic(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        normalize_chat({"messages": [{"role": "user", "content": "test"}]} | changes, "messages")


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
async def test_asgi_static_fallback_or_error(path: str) -> None:
    app = FastAPI()
    app.add_middleware(InferenceContract)
    hooks = GatewayHooks()

    @app.post(path)
    async def provider(req: Request) -> JSONResponse:
        data = await req.json()
        ctx = current.get()
        assert ctx
        ctx.alias = "chat"
        ctx.fallback_text = data.get("text", "")
        ctx.stream = data.get("stream", False)
        attempts = AttemptWindow(asyncio.get_running_loop().time() + 15, source="chat")
        hooks.attempts.set(attempts)
        await hooks.async_pre_call_deployment_hook({"model_info": {"id": "chan"}}, None)
        status = data.get("status", 503)
        await hooks.async_post_call_failure_deployment_hook({}, Failure(status), None)
        return JSONResponse({"error": "private"}, status)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        static = await client.post(path, json={"text": "暂停服务"})
        assert static.headers["x-shuheng-fallback"] == "static"
        assert static.headers["x-shuheng-attempts"] == "1"
        assert "暂停服务" in static.text and not any(static.json()["usage"].values())
        assert static.json()["model"] == "chat"
        for case in (
            {"text": "暂停服务", "status": 400},
            {"text": "暂停服务", "stream": True, "status": 503},
            {"status": 429},
        ):
            response = await client.post(path, json=case)
            assert response.status_code == case["status"]
            assert response.headers["retry-after"] == "4"
            assert response.headers["x-ratelimit-remaining-tokens"] == "0"
            assert "x-api-key" not in response.headers
            assert response.json()["error"]["upstream_error"] == {
                "type": "api_error",
                "code": "overloaded",
            }
            assert all(v not in response.text for v in ("secret", "private", "暂停服务"))


async def test_stream_first_byte_budget_real_closure_partial_metering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(traffic, "samples", traffic.samples.copy())
    traffic.samples.clear()
    app = FastAPI()
    app.add_middleware(InferenceContract)
    usage, content = AsyncMock(), AsyncMock()
    hooks = GatewayHooks(usage, content, moderation=ModerationGate(enabled=False))
    auth = SimpleNamespace(
        metadata={"kind": "customer", "token_id": "t", "gw_customer_org_id": "o"}
    )
    request = {
        "model": "chat",
        "stream": True,
        "litellm_call_id": "call",
        "messages": [{"role": "user", "content": "hi"}],
        "metadata": {"gw_billing": {"hold_id": "held"}},
    }
    closed = asyncio.Event()

    async def stream() -> Any:
        try:
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="中断前"))]
            )
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="未下发"))]
            )
        finally:
            closed.set()

    async def output() -> Any:
        chunks = hooks.async_post_call_streaming_iterator_hook(auth, stream(), request)
        await anext(chunks)
        yield "data: hello\n\n"
        await chunks.aclose()

    @app.post("/v1/chat/completions")
    async def start() -> StreamingResponse:
        router = SimpleNamespace(settings=lambda: SimpleNamespace(as_dict=lambda: {"timeout": 3}))
        limits = AdmissionLimits(connect_ms=30, first_token_ms=1000)
        attempts = AttemptWindow.begin(router, request, limits)
        assert attempts
        hooks.attempts.set(attempts)
        data: dict[str, Any] = {"model_info": {"id": "a"}}
        attempts.before(data)
        assert data["timeout"].connect == 0.03
        return StreamingResponse(output(), media_type="text/event-stream")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post("/v1/chat/completions")
    assert response.text == "data: hello\n\n"
    assert closed.is_set()
    event = usage.publish.await_args.args[0]
    assert event.hold_id == "held" and event.usage.output_tokens > 0 and not event.succeeded
    assert event.usage_source == "estimated"
    content.publish.assert_not_awaited()
    [summary] = traffic.summary()
    assert summary["interrupted"] == summary["streamed"] == summary["first_samples"] == 1
    assert summary["overhead_p99_ms"] >= 0


async def test_total_attempt_limit_and_terminal_error() -> None:
    hooks = GatewayHooks()
    attempts = AttemptWindow(asyncio.get_running_loop().time() + 1, limit=2)
    hooks.attempts.set(attempts)
    a, b = [{"model_info": {"id": n}} for n in ("a", "b")]
    attempts.before(a.copy())
    attempts.failed(Failure(429))
    assert await hooks.async_filter_deployments("x", [a, b], None) == [b]
    attempts.before(b.copy())
    attempts.failed(Failure(503))
    with pytest.raises(ProxyException) as rejected:
        attempts.before(a.copy())
    assert rejected.value.type == "attempt_limit"
    for status in (400, 401, 403, 404, 422):
        attempts = AttemptWindow(asyncio.get_running_loop().time() + 1)
        attempts.before(a.copy())
        attempts.failed(Failure(status))
        with pytest.raises(Failure):
            attempts.before(b.copy())


async def test_v1_retirement_points_to_v2(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    app.add_middleware(InferenceContract)
    reserve = AsyncMock()
    hooks = GatewayHooks(reserver=reserve)
    auth = SimpleNamespace(metadata={"kind": "internal", "department_id": "d", "token_id": "t"})
    limits = AdmissionLimits(
        endpoints=[
            EndpointVersion(endpoint="messages", v2="all", sunset=date(2020, 1, 1), retire=True)
        ]
    )
    monkeypatch.setattr("gateway_ext.admission.config", lambda _: limits)

    @app.post("/v1/messages")
    async def provider() -> JSONResponse:
        try:
            await hooks.async_pre_call_hook(auth, None, {}, "messages")
        except ProxyException:
            return JSONResponse({"error": "wrapped"}, 503)
        return JSONResponse({"ok": True})

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        old = await client.post("/v1/messages")
        assert old.status_code == 410 and "/v2/messages" in old.headers["link"]
        reserve.reserve.assert_not_awaited()
        assert (await client.post("/v2/messages")).status_code == 200
        reserve.reserve.assert_awaited_once()
