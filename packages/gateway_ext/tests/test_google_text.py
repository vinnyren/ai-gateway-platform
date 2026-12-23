"""本地 LiteLLM 原生 Google 文本适配器请求。所有模型 HTTP 都在传输前拦截。"""

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import litellm
import pytest
from fastapi import FastAPI, Request
from litellm.proxy._types import ProxyException
from litellm.router import Router
from starlette.responses import JSONResponse

from gateway_ext import google_text, traffic
from gateway_ext.billing import Reserver
from gateway_ext.hooks import GatewayHooks
from gateway_ext.http_contract import InferenceContract
from gateway_ext.moderation import ModerationGate, request_text
from gw_contracts.billing_state import ReserveResult
from gw_contracts.inference import finish_google, normalize_google
from gw_contracts.moderation import ModerationResult
from gw_contracts.price_snapshot import PriceSnapshot


def sample() -> dict[str, Any]:
    return {
        "contents": [{"role": "user", "parts": [{"text": "什么颜色"}]}],
        "systemInstruction": {"parts": [{"text": "用中文回答"}]},
        "generationConfig": {"maxOutputTokens": 30, "temperature": 0.2, "stopSequences": ["!"]},
    }


def test_parameters_and_sanitized_native_text() -> None:
    invalid: dict[str, Any]
    for invalid in (
        {"stream": True},
        {"generationConfig": {"candidateCount": 2}},
        {"generationConfig": {"temperature": 3}},
        {"generationConfig": {"maxOutputTokens": True}},
        {"generationConfig": {"responseModalities": ["AUDIO"]}},
        {"extra_body": {"contents": []}},
        {"contents": [{"parts": [{"inlineData": {"data": "x"}}]}]},
    ):
        with pytest.raises(ValueError):
            normalize_google({**sample(), **invalid}, 30)
    data = sample()
    data.pop("generationConfig")
    normalize_google(data, 100)
    assert data["max_output_tokens"] == 100 and data["generationConfig"]["maxOutputTokens"] == 100
    assert request_text(data) == "用中文回答\n什么颜色"
    data["input"][1] = "已遮蔽"
    finish_google(data)
    assert "max_output_tokens" not in data and "input" not in data
    assert data["contents"][0]["parts"] == [{"text": "已遮蔽"}]


async def test_cannot_split_output_to_skip_moderation() -> None:
    detector = AsyncMock()
    detector.moderate.return_value = ModerationResult(
        blocked=True, labels=("禁止",), provider="test"
    )
    gate = ModerationGate(detector, AsyncMock(), enabled=True, fail_open=False)
    auth = SimpleNamespace(
        metadata={"kind": "customer", "token_id": "t", "gw_customer_org_id": "org"}
    )
    parts = [{"text": "分"}, {"text": "段"}]
    with pytest.raises(ProxyException) as error:
        await google_text.verify(
            gate,
            auth,
            {},
            {
                "candidates": [{"content": {"parts": parts}}],
                "usageMetadata": {"promptTokenCount": 1},
            },
            None,
        )
    assert detector.moderate.await_args.args[0] == "分段"
    assert error.value.type == "content_policy_violation"
    with pytest.raises(ProxyException) as error:
        await google_text.verify(gate, auth, {}, {"candidates": []}, None)
    assert int(error.value.code) == 502


async def test_native_http_adapter_hold_and_actual_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    async def intercept(transport: Any, request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(
            200,
            request=request,
            json={
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": "蓝色"}]},
                        "finishReason": "STOP",
                        "index": 0,
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 23,
                    "candidatesTokenCount": 4,
                    "thoughtsTokenCount": 3,
                    "cachedContentTokenCount": 1,
                    "totalTokenCount": 30,
                },
                "modelVersion": "gemini-2.0-flash",
            },
        )

    reserve = Reserver()
    state = AsyncMock()
    state.reserve_with_team.return_value = (ReserveResult.OK, None)
    sell = {
        "tiers": {
            "standard": {
                "sample": {"currency": "CNY", "input": 2_000_000_000, "output": 10_000_000_000}
            }
        }
    }
    monkeypatch.setattr(reserve, "_billing", lambda: state)
    monkeypatch.setattr(reserve, "_backlog_ok", AsyncMock(return_value=True))
    monkeypatch.setattr(
        reserve, "_price_snapshot", AsyncMock(return_value=PriceSnapshot(version=2, sell=sell))
    )
    usage = AsyncMock()
    done = asyncio.Event()
    usage.publish.side_effect = lambda *_: done.set()
    hooks = GatewayHooks(
        publisher=usage,
        content_publisher=AsyncMock(),
        reserver=reserve,
        moderation=ModerationGate(enabled=False),
    )
    monkeypatch.setenv("DISABLE_AIOHTTP_TRANSPORT", "true")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", intercept)
    monkeypatch.setattr(litellm, "callbacks", [hooks])
    monkeypatch.setattr(litellm, "_async_success_callback", [hooks])
    monkeypatch.setattr(litellm, "success_callback", [])
    router = Router(
        model_list=[
            {
                "model_name": "sample",
                "litellm_params": {
                    "model": "gemini/gemini-2.0-flash",
                    "api_key": "fake",
                    "api_base": "https://mock.invalid/v1beta",
                    "max_retries": 0,
                },
                "model_info": {
                    "id": "google-sandbox",
                    "gw_model_kind": "small_chat",
                    "gw_context_tokens": 1000,
                },
            }
        ],
        enable_pre_call_checks=True,
        num_retries=0,
    )
    hooks.proxy = SimpleNamespace(llm_router=router)
    meta = {
        "kind": "customer",
        "token_id": "t",
        "gw_customer_org_id": "org",
        "portal_policy": {"access": {"endpoints": ["google_text"]}},
    }
    auth = SimpleNamespace(metadata=meta)
    app = FastAPI()
    app.add_middleware(InferenceContract)

    @app.post("/v1beta/models/{model}:generateContent")
    async def native(model: str, request: Request) -> JSONResponse:
        body = await request.json()
        data = {"model": model, "metadata": {"user_api_key_auth_metadata": meta}, **body}
        try:
            await hooks.async_pre_call_hook(auth, None, data, "agenerate_content")
            response = await router.agenerate_content(**data)
            checked = await hooks.async_post_call_success_hook(data, auth, response)
        except ProxyException as exc:
            return JSONResponse({}, int(exc.code))
        return JSONResponse(checked.model_dump(exclude_none=True))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        path = "/v1beta/models/sample:generateContent"
        bad = await client.post(path, json={**sample(), "model": "other"})
        assert bad.status_code == 400
        ok = await client.post(path, json=sample())
        assert ok.status_code == 200, ok.text
        assert ok.json()["candidates"][0]["content"]["parts"] == [{"text": "蓝色"}]
        assert traffic.samples[-1].path == "/google/generate"
    assert len(calls) == 1
    url, payload = calls[0]
    assert url == "/v1beta/models/gemini-2.0-flash:generateContent"
    assert payload["generationConfig"] == sample()["generationConfig"]
    assert (
        payload["contents"] == sample()["contents"]
        and payload["systemInstruction"] == sample()["systemInstruction"]
    )
    assert "gw_billing" not in str(payload) and "input" not in payload
    await asyncio.wait_for(done.wait(), 3)
    hold = state.reserve_with_team.await_args.args[0]
    assert hold.amount_micros >= 300_000
    event = usage.publish.await_args.args[0]
    assert event.hold_id == hold.hold_id
    assert event.usage.input_tokens == 22 and event.usage.cache_read_tokens == 1
    assert event.usage.output_tokens == 4 and event.usage.reasoning_tokens == 3
