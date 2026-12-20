"""使用固定 LiteLLM 路由和拦截的 HTTP 上游，核对计量和预扣。"""

import asyncio
import io
import wave
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import litellm
import pytest
from litellm.router import Router

from gateway_ext.billing import Reserver
from gateway_ext.hooks import GatewayHooks
from gateway_ext.http_contract import RequestContext, current
from gateway_ext.media_meter import normalize, seconds
from gateway_ext.moderation import ModerationGate
from gw_contracts.billing_state import ReserveResult
from gw_contracts.price_snapshot import PriceSnapshot


def sample(frames: int = 8001) -> io.BytesIO:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        f.writeframes(bytes(2 * frames))
    buf.seek(0)
    buf.name = "sample.wav"
    return buf


def test_file_and_image_guards() -> None:
    assert seconds(sample()) == 2
    assert seconds(sample(8000)) == 1
    for file in (
        sample(0),
        sample(8000 * 300 + 1),
        io.BytesIO(sample().getvalue()[:-1]),
        io.BytesIO(b"fake"),
    ):
        with pytest.raises(ValueError):
            seconds(file)
    for invalid in (
        {"n": 0},
        {"n": 11},
        {"n": True},
        {"extra_body": {"n": 20}},
        {"stream": True},
        {"n": 5},
    ):
        with pytest.raises(ValueError):
            normalize({"prompt": "test", **invalid}, "image_generation", 4)


@pytest.mark.parametrize("kind", ["image_generation", "transcription"])
async def test_real_media_router_sandbox(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    image = kind == "image_generation"

    async def send(
        client: httpx.AsyncClient, request: httpx.Request, *args: Any, **kwargs: Any
    ) -> httpx.Response:
        calls.append(request.url.path)
        result = (
            {"created": 1234, "data": [{"url": "https://example.invalid/image.png"}]}
            if image
            else {"text": "欢迎"}
        )
        return httpx.Response(200, request=request, json=result)

    sell = {
        "tiers": {"standard": {"sample": {"currency": "CNY", "input": 30_000_000_000, "output": 0}}}
    }
    reserve = Reserver()
    state = AsyncMock()
    state.reserve.return_value = ReserveResult.OK
    monkeypatch.setattr(reserve, "_billing", lambda: state)
    monkeypatch.setattr(reserve, "_backlog_ok", AsyncMock(return_value=True))
    monkeypatch.setattr(
        reserve, "_price_snapshot", AsyncMock(return_value=PriceSnapshot(version=2, sell=sell))
    )
    usage = AsyncMock()
    done = asyncio.Event()
    usage.publish.side_effect = lambda *_: done.set()
    hooks = GatewayHooks(
        reserver=reserve,
        publisher=usage,
        content_publisher=AsyncMock(),
        moderation=ModerationGate(enabled=False),
    )
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(litellm, "callbacks", [hooks])
    monkeypatch.setattr(litellm, "_async_success_callback", [hooks])
    monkeypatch.setattr(litellm, "success_callback", [])
    monkeypatch.setenv("DISABLE_AIOHTTP_TRANSPORT", "true")
    router = Router(
        model_list=[
            {
                "model_name": "sample",
                "litellm_params": {
                    "model": "openai/dall-e-2" if image else "openai/whisper-1",
                    "api_key": "fake",
                    "api_base": "https://mock.invalid/v1",
                    "max_retries": 0,
                },
                "model_info": {
                    "id": "media-trial",
                    "mode": kind if image else "audio_transcription",
                    "gw_model_kind": kind,
                },
            }
        ],
        enable_pre_call_checks=True,
        num_retries=0,
    )
    hooks.proxy = SimpleNamespace(llm_router=router)
    meta = {"token_id": "token-1", "gw_customer_org_id": "org-1", "kind": "customer"}
    auth = SimpleNamespace(metadata=meta)
    data: dict[str, Any] = {
        "model": "sample",
        "metadata": {"user_api_key_auth_metadata": meta, "gw_media_units": 250},
    }
    data.update({"prompt": "blue square", "n": 2} if image else {"file": sample()})
    ctx = RequestContext()
    reset = current.set(ctx)
    try:
        await hooks.async_pre_call_hook(auth, None, data, kind)
        assert state.reserve.await_args.args[0].amount_micros == 60000
        response = await getattr(router, "a" + kind)(**data)
        if image:
            await hooks.async_post_call_success_hook(data, auth, response)
        else:
            await hooks.async_post_call_response_headers_hook(data, auth, response)
        await asyncio.wait_for(done.wait(), timeout=4)
        assert ctx.media_quantity == (1 if image else 2)
        assert calls == ["/v1/images/generations" if image else "/v1/audio/transcriptions"]
        usage.publish.assert_awaited_once()
        event = usage.publish.await_args.args[0]
        assert event.usage.input_tokens == ctx.media_quantity and not event.usage.output_tokens
        assert event.hold_id == state.reserve.await_args.args[0].hold_id
    finally:
        current.reset(reset)
