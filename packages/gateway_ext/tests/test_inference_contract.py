"""经 ASGI 和真实 Hook 验证客户端错误契约、隔离、首字节及拒绝时点。"""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, Request
from litellm.proxy._types import ProxyException
from redis.exceptions import RedisError
from starlette.responses import JSONResponse, StreamingResponse

from gateway_ext import routing
from gateway_ext.attempts import AttemptWindow
from gateway_ext.hooks import GatewayHooks
from gateway_ext.http_contract import InferenceContract
from gateway_ext.lens_guard import ModelGuards
from gw_contracts.request_trace import RequestTrace


@pytest.mark.parametrize(
    "bad",
    [
        {"messages": []},
        {"messages": [{"content": "missing role"}]},
        {"max_tokens": True},
        {"max_tokens": 8, "max_completion_tokens": 9},
        {"n": 0},
        {"stream": "true"},
        {"extra_body": {"messages": []}},
        {"temperature": 3},
        {"top_p": -1},
        {"stop": [False]},
    ],
)
def test_chat_validation(bad: dict[str, Any]) -> None:
    router = Mock()
    router.registry().deployments.return_value = [{"model_info": {"gw_model_kind": "large_chat"}}]
    data = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    assert not routing.check_request(router, data, "completion")
    assert data["stream"] is False
    with pytest.raises(ProxyException, match=r".+"):
        routing.check_request(router, data | bad, "completion")


async def test_asgi_errors_and_stream() -> None:
    app = FastAPI()
    app.add_middleware(InferenceContract)
    traces: list[RequestTrace] = []
    reserve = AsyncMock()
    hooks = GatewayHooks(trace_publisher=traces.append, reserver=reserve)
    auth = SimpleNamespace(
        metadata={
            "kind": "internal",
            "department_id": "d",
            "token_id": "t",
            "allowed_cidrs": ["192.0.2.0/24"],
        }
    )

    @app.post("/v1/chat/completions")
    async def reject(req: Request) -> JSONResponse:
        try:
            await hooks.async_pre_call_hook(auth, None, await req.json(), "acompletion")
        except ProxyException as exc:
            return JSONResponse({"error": str(exc)}, status_code=int(exc.code))
        raise AssertionError

    @app.post("/v1/messages")
    async def provider() -> JSONResponse:
        return JSONResponse(
            {"error": "upstream-secret"},
            429,
            {"x-ratelimit-limit-tokens": "3", "x-request-id": "provider-id"},
        )

    @app.post("/v1/embeddings")
    async def timeout() -> None:
        AttemptWindow.begin(
            SimpleNamespace(settings=lambda: SimpleNamespace(as_dict=lambda: {"timeout": 0.005})),
            {},
        )
        await asyncio.sleep(0.05)

    @app.post("/v1/responses")
    async def stream() -> StreamingResponse:
        return StreamingResponse(iter(["data: first\n\n", "data: [DONE]\n\n"]))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        result = await client.post(
            "/v1/chat/completions", json={"model": "m"}, headers={"x-request-id": "untrusted"}
        )
        assert result.status_code == 403
        assert result.headers["x-request-id"] == traces[0].request_id != "untrusted"
        assert result.json()["error"]["code"] == "ip_not_allowed"
        reserve.reserve.assert_not_awaited()
        result = await client.post("/v1/messages")
        assert result.json()["type"] == "error"
        assert result.json()["error"]["type"] == "rate_limit_error"
        assert "upstream-secret" not in result.text
        assert result.headers["x-request-id"] == result.json()["request_id"] != "provider-id"
        assert result.headers["retry-after"] == "1"
        assert result.headers["x-ratelimit-limit-tokens"] == "3"
        assert (await client.post("/v1/embeddings")).status_code == 504
        result = await client.post("/v1/responses")
        assert result.text == "data: first\n\ndata: [DONE]\n\n"


async def test_attempt_deadline_classification_and_disconnect() -> None:
    attempts = AttemptWindow(deadline=asyncio.get_running_loop().time() + 1)
    params = {"max_retries": 3, "timeout": 30}
    attempts.before(params)
    assert params["max_retries"] == 0 and 0 < params["timeout"] <= 1
    for status in (429, 503, 400):
        exc = httpx.HTTPError("test")
        exc.status_code = status
        attempts.failed(exc)
        if status != 400:
            attempts.before(params)
    with pytest.raises(httpx.HTTPError):
        attempts.before(params)
    closed = asyncio.Event()

    async def stream() -> Any:
        try:
            yield "hi"
            yield "more"
        finally:
            closed.set()

    chunks = GatewayHooks().async_post_call_streaming_iterator_hook(None, stream(), {})
    assert await anext(chunks) == "hi"
    await chunks.aclose()
    assert closed.is_set()


async def test_cold_guard_failure_is_closed() -> None:
    client = AsyncMock()
    client.hget.side_effect = RedisError()
    with pytest.raises(ProxyException) as error:
        await ModelGuards().read(client, "chat")
    assert error.value.type == "lens_guard_unavailable"
