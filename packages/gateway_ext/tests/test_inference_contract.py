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
    data: dict[str, Any] = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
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

    class ProviderError(httpx.HTTPError):
        status_code: int

    for status in (429, 503, 400):
        exc = ProviderError("test")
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


async def test_authenticated_version_pilot_and_client_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import uuid

    import redis.asyncio as redis

    from gateway_ext import replay
    from gw_contracts.admission import AdmissionLimits, EndpointVersion

    if not os.getenv("WORKER_TEST_VALKEY_URL"):
        pytest.skip("需要独立 Valkey")
    cache = redis.from_url(os.environ["WORKER_TEST_VALKEY_URL"])
    monkeypatch.setattr(replay, "_shared_client", lambda: cache)
    tenant = uuid.uuid4()
    config = AdmissionLimits(
        endpoints=[
            EndpointVersion.model_validate(
                {"endpoint": "messages", "v2": "pilot", "tenants": [tenant], "sunset": "2028-01-01"}
            )
        ]
    )
    app = FastAPI()
    app.add_middleware(InferenceContract)
    reserve = AsyncMock()
    hooks = GatewayHooks(reserver=reserve)
    monkeypatch.setattr("gateway_ext.admission.config", lambda _: config)
    key = {"kind": "internal", "department_id": str(tenant), "token_id": uuid.uuid4().hex}

    @app.post("/v1/messages")
    async def respond(request: Request) -> JSONResponse:
        data = await request.json()
        try:
            await hooks.async_pre_call_hook(SimpleNamespace(metadata=key), None, data, "messages")
        except ProxyException as exc:
            return JSONResponse({"error": str(exc)}, int(exc.code))
        return JSONResponse({"ok": True})

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client:
            assert "2028" in (await client.post("/v1/messages", json={})).headers["sunset"]

            async def send(model: str) -> httpx.Response:
                return await client.post(
                    "/v2/messages", json={"model": model}, headers={"Idempotency-Key": "order"}
                )

            results = await asyncio.gather(send("chat"), send("chat"))
            success, duplicate = sorted(results, key=lambda r: r.status_code)
            assert success.status_code == 200 and success.headers["x-shuheng-api-version"] == "v2"
            assert duplicate.status_code == 409
            original = success.headers["x-request-id"]
            assert duplicate.json()["error"]["original_request_id"] == original
            assert (await send("chat")).json()["error"]["original_status"] == "200"
            assert (await send("other")).json()["error"]["code"] == "idempotency_conflict"
            assert reserve.reserve.await_count == 2
            key["department_id"] = str(uuid.uuid4())
            assert (await send("chat")).status_code == 403
    finally:
        await cache.aclose()


async def test_project_rejection_keeps_402_when_wrapped_as_router_failure() -> None:
    from gateway_ext.billing import _reject

    app = FastAPI()
    app.add_middleware(InferenceContract)
    hooks = GatewayHooks()
    budget = AsyncMock()
    budget.reserve.side_effect = _reject(402, "project_budget_exceeded", "项目日预算不足")

    @app.post("/v1/chat/completions")
    async def reject() -> JSONResponse:
        hooks.project.set(budget)
        try:
            await hooks.async_pre_call_deployment_hook({}, None)
        except ProxyException:
            return JSONResponse({"error": "internal routing error"}, 503)
        raise AssertionError

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post("/v1/chat/completions")
        assert response.status_code == 402
        assert response.json()["error"]["code"] == "project_budget_exceeded"
        assert "internal routing error" not in response.text


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/messages"])
@pytest.mark.parametrize("budget", [True, False])
async def test_litellm_auth_budget_vs_throttle(path: str, budget: bool) -> None:
    from litellm.proxy._types import ProxyErrorTypes

    from gateway_ext.launch import install_budget_errors

    app = FastAPI()
    app.add_middleware(InferenceContract)

    @app.exception_handler(ProxyException)
    async def error(request: Request, exc: ProxyException) -> JSONResponse:
        return JSONResponse({"error": exc.to_dict()}, status_code=429)

    install_budget_errors(app)

    @app.post(path)
    async def denied() -> None:
        raise ProxyException(
            message="Team=private",
            type=ProxyErrorTypes.budget_exceeded if budget else "rate_limit_exceeded",
            param=None,
            code=429,
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(path, json={"model": "m"})
        assert response.status_code == 429 and "private" not in response.text
        body = response.json()["error"]
        assert body["code"] == ("budget_exceeded" if budget else "rate_limit_exceeded")
        assert ("预算" in body["suggestion"]) is budget
        if path.endswith("/messages"):
            assert body["type"] == "rate_limit_error"


async def test_cost_exclusion_is_not_rate_limit_and_fallback_can_recover() -> None:
    from gateway_ext.cost_routing import CostFilter
    from gw_contracts.cost_routing import CostInput, CostPlan

    app = FastAPI()
    app.add_middleware(InferenceContract)
    hooks = GatewayHooks()
    plan = CostPlan(floor=70, channels=[CostInput(channel="rank-new", quality=85)])
    deployment: dict[str, Any] = {
        "model_info": {"id": "rank-new", "gw_model_kind": "rerank", "gw_request_cost_micros": 5000},
        "litellm_params": {"input_cost_per_token": 0.0, "output_cost_per_token": 0.0},
    }
    unscored = {**deployment, "model_info": {**deployment["model_info"], "id": "rank-old"}}

    @app.post("/v1/rerank")
    async def choose(fallback: bool = False) -> JSONResponse:
        cost = CostFilter(plan, 14, 0)
        hooks.cost.set(cost)
        assert await hooks.async_filter_deployments("rank", [unscored], None) == []
        if fallback:
            assert await hooks.async_filter_deployments("rank", [deployment], None) == [deployment]
        return JSONResponse({"error": "not public"}, 429)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        denied = await client.post("/v1/rerank")
        assert denied.status_code == 503
        assert denied.json()["error"]["code"] == "routing_policy_excluded"
        assert "rank-old" not in denied.text and "not public" not in denied.text
        limited = await client.post("/v1/rerank?fallback=true")
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "rate_limit_exceeded"
    other = {
        **deployment,
        "model_info": {
            **deployment["model_info"],
            "id": "aa-expensive",
            "gw_request_cost_micros": 7000,
        },
    }
    priced = CostFilter(CostPlan(), 14, 0).choose("rank", [other, deployment], set())
    assert priced.chosen == "rank-new"
    assert {c.channel: c.score_micros for c in priced.candidates} == {
        "rank-new": 5000,
        "aa-expensive": 7000,
    }
