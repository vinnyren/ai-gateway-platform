"""只启动 ASGI 本地回环与独立 Valkey，不建立透传连接。"""

import asyncio
import os
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import redis.asyncio as redis
from fastapi import FastAPI, Request
from litellm.proxy._types import ProxyException
from starlette.responses import JSONResponse

from gateway_ext import admission, traffic
from gateway_ext.billing import Reserver
from gateway_ext.hooks import GatewayHooks
from gateway_ext.http_contract import InferenceContract
from gateway_ext.moderation import ModerationGate
from gw_contracts.admission import AdmissionLimits, ScopeLimit
from gw_contracts.billing_state import ReserveResult
from gw_contracts.price_snapshot import PriceSnapshot


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("GATEWAY_TRUSTED_PROXY_HOPS", "0")
    sell = {
        "tiers": {
            "standard": {"pass/catalog": {"currency": "CNY", "input": 30_000_000_000, "output": 0}}
        }
    }
    reserve = Reserver()
    state = AsyncMock()
    state.reserve_with_team.return_value = (ReserveResult.OK, None)
    monkeypatch.setattr(reserve, "_billing", lambda: state)
    monkeypatch.setattr(reserve, "_backlog_ok", AsyncMock(return_value=True))
    monkeypatch.setattr(
        reserve, "_price_snapshot", AsyncMock(return_value=PriceSnapshot(version=2, sell=sell))
    )
    usage = AsyncMock()
    traces: list[Any] = []
    hooks = GatewayHooks(
        reserver=reserve,
        publisher=usage,
        trace_publisher=traces.append,
        moderation=ModerationGate(enabled=False),
    )
    meta = {
        "token_id": uuid.uuid4().hex,
        "gw_customer_org_id": "org-1",
        "kind": "customer",
        "portal_policy": {"tags": ["pass.catalog"], "access": {"endpoints": ["passthrough"]}},
    }
    app = FastAPI()
    app.add_middleware(InferenceContract)

    @app.post("/portal-proxy/catalog")
    async def fixed(request: Request) -> JSONResponse:
        body = await request.json()
        auth = SimpleNamespace(metadata=meta)

        async def pre() -> dict[str, Any]:
            return await hooks.async_pre_call_hook(auth, None, body, "pass_through_endpoint")

        try:
            unchanged = await asyncio.create_task(pre())
        except ProxyException as exc:
            return JSONResponse({"private": "hidden"}, status_code=int(exc.code))
        await hooks._emit(
            {
                "standard_logging_object": {
                    "id": "other",
                    "call_type": "pass_through_endpoint",
                    "status": "success",
                    "metadata": {
                        "user_api_key_auth_metadata": meta,
                        "usage_object": {"prompt_tokens": 10},
                    },
                }
            }
        )
        return JSONResponse(unchanged, status_code=502 if body.get("fail") else 200)

    @app.post("/portal-proxy/missing")
    async def missing() -> dict[str, str]:
        return {"private": "hidden"}

    return SimpleNamespace(
        meta=meta,
        hooks=hooks,
        usage=usage,
        state=state,
        traces=traces,
        http=httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local"),
    )


async def test_meter_once_on_final_response(local: Any) -> None:
    raw = {"model": "other", "query": "对账"}
    async with local.http as http:
        ok = await http.post("/portal-proxy/catalog", json=raw)
        assert ok.status_code == 200, ok.text
        assert ok.json() == raw
        assert ok.headers["x-shuheng-usage-unit"] == "request"
        assert ok.headers["x-shuheng-usage-quantity"] == "1"
        hold = local.state.reserve_with_team.await_args.args[0]
        assert hold.amount_micros == 30000
        event = local.usage.publish.await_args.args[0]
        assert event.hold_id == hold.hold_id and event.call_id == ok.headers["x-request-id"]
        assert event.model == "pass/catalog" and event.usage.input_tokens == 1
        assert event.reservation.billing_tags == ("pass.catalog",)
        assert local.traces[-1].stage == "complete"
        assert traffic.samples[-1].path == "/portal/proxy"
        bad = await http.post("/portal-proxy/catalog", json={"fail": True})
        assert bad.status_code == 502
        assert "fail" not in bad.text
        local.state.release.assert_awaited_once_with(
            "org-1", local.state.reserve_with_team.await_args.args[0].hold_id
        )
        local.usage.publish.assert_awaited_once()


async def test_no_implicit_or_client_supplied_authorization(local: Any) -> None:
    endpoint = "/portal-proxy/catalog"
    async with local.http as http:
        blocked = await http.post("/portal-proxy/missing", json={})
        assert blocked.status_code == 502 and "hidden" not in blocked.text
        for field in ("stream", "metadata", "proxy_server_request", "litellm_params"):
            rejected = await http.post(endpoint, json={field: True})
            assert rejected.status_code == 400
        local.meta["allowed_cidrs"] = ["192.0.2.0/24"]
        rejected = await http.post(
            endpoint,
            headers={"x-forwarded-for": "192.0.2.3"},
            json={"metadata": {"requester_ip_address": "192.0.2.3"}},
        )
        assert rejected.json()["error"]["code"] == "ip_not_allowed"
        local.meta.pop("allowed_cidrs")
        local.meta["portal_policy"]["access"]["endpoints"] = ["chat"]
        rejected = await http.post(endpoint, json={})
        assert rejected.json()["error"]["code"] == "endpoint_not_allowed"
        local.meta["portal_policy"] = {}
        rejected = await http.post(endpoint, json={"portal_policy": {"tags": ["pass.catalog"]}})
        assert (
            rejected.status_code == 403 and rejected.json()["error"]["code"] == "pass_not_allowed"
        )
    local.usage.publish.assert_not_awaited()
    local.state.reserve_with_team.assert_not_awaited()


async def test_pass_rejects_raw_data_if_policy_requires_redaction(local: Any) -> None:
    async def mask(auth: Any, data: dict[str, Any]) -> None:
        data["input"] = "[内容已隐藏]"

    local.hooks.moderation.check_input = mask
    async with local.http as http:
        rejected = await http.post("/portal-proxy/catalog", json={"value": "需脱敏"})
    assert rejected.status_code == 400
    assert rejected.json()["error"]["code"] == "content_policy_violation"
    local.state.reserve_with_team.assert_not_awaited()


async def test_rate_limit_and_concurrency_release(
    local: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not os.getenv("WORKER_TEST_VALKEY_URL"):
        pytest.skip("需要独立 Valkey")
    cache = redis.from_url(os.environ["WORKER_TEST_VALKEY_URL"])
    limits = AdmissionLimits(scopes=[ScopeLimit(scope="key", parallel=1, rpm=2)])
    monkeypatch.setattr(admission, "_shared_client", lambda: cache)
    monkeypatch.setattr(admission, "config", lambda _: limits)
    try:
        async with local.http as http:
            for status in (200, 200, 429):
                response = await http.post("/portal-proxy/catalog", json={})
                assert response.status_code == status, response.text
            assert response.json()["error"]["code"] == "rate_limit_key_rpm"
            assert local.usage.publish.await_count == 2
    finally:
        await cache.aclose()
