import hmac
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from litellm.proxy._types import ProxyException
from litellm.types.integrations.customer_budget import CustomerBudgetEvent

from gateway_ext import downstream
from gateway_ext.hooks import GatewayHooks
from gw_contracts.downstream import ACCESS_KEY, CustomerAccess, CustomerDelivery
from gw_contracts.litellm_admin import hash_key


async def test_before_registration_and_after_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    token_id = uuid4()
    key = "sk-local-test"
    config = CustomerAccess(token_id=token_id, key_hash=hash_key(key), org_alias="acme")
    store = AsyncMock()
    store.get.return_value = config.model_dump_json()
    monkeypatch.setattr(downstream, "_shared_client", lambda: store)
    app = FastAPI()
    app.add_middleware(downstream.CustomerGate)
    auth = SimpleNamespace(
        metadata={"token_id": str(token_id)},
        customer_hierarchy=SimpleNamespace(
            customer_org_alias="acme", customer_member_id="user-1", customer_team_id="team-x"
        ),
    )
    hits = []

    @app.post("/inference")
    async def infer() -> dict[str, bool]:
        hits.append(1)
        try:
            downstream.check_customer(auth)
        except ProxyException:
            raise HTTPException(403, "after") from None
        return {"ok": True}

    org = "x-litellm-customer-org-alias"
    member = "x-litellm-customer-member-id"
    team = "x-litellm-customer-team-id"
    headers = {"authorization": "Bearer " + key, org: "acme", member: "user-1", team: "team-x"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for change in (
            {"authorization": "Bearer sk-other"},
            {org: "cross"},
            {member: "a,b"},
            {member: ""},
            {team: "../admin"},
            {"api-key": "sk-other"},
        ):
            assert (await client.post("/inference", headers=headers | change)).status_code == 403
        assert (
            await client.post("/inference", headers=[*headers.items(), (org, "other")])
        ).status_code == 403
        store.get.return_value = None
        assert (await client.post("/inference", headers=headers)).status_code == 403
        store.get.side_effect = TimeoutError()
        assert (await client.post("/inference", headers=headers)).status_code == 503
        assert not hits
        store.get.side_effect = None
        store.get.return_value = config.model_dump_json()
        assert (await client.post("/inference", headers=headers)).status_code == 200
        assert (
            await client.post("/inference", headers=headers | {team: "different"})
        ).status_code == 403
        auth.customer_hierarchy = None
        assert (await client.post("/inference", headers=headers)).status_code == 403
        config.strict = False
        store.get.return_value = config.model_dump_json()
        assert (await client.post("/inference", headers=headers)).status_code == 200
        store.reset_mock()
        assert (
            await client.post("/inference", headers={"x-litellm-end-user-id": "legacy"})
        ).status_code == 200
        store.get.assert_not_called()


async def test_webhook_disabled_signs_retries_and_redacts(monkeypatch: pytest.MonkeyPatch) -> None:
    event = CustomerBudgetEvent(
        event="soft_budget_crossed",
        scope="customer_member",
        entity_id="c1",
        spend=80,
        budget=80,
        period="lifetime",
        timestamp=datetime.now(UTC),
    )
    client = MagicMock()
    client.get = AsyncMock(return_value=CustomerAccess().model_dump_json())
    pipe = MagicMock()
    pipe.execute = AsyncMock()
    client.pipeline.return_value.__aenter__.return_value = pipe
    monkeypatch.setattr(downstream, "_shared_client", lambda: client)
    hook = GatewayHooks()
    await hook.async_on_customer_budget_event(event)
    client.get.assert_awaited_once_with(ACCESS_KEY)
    client.pipeline.assert_not_called()
    client.get.return_value = CustomerAccess(webhook=True).model_dump_json()
    monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_URL", "http://invalid.test/")
    monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_SECRET", "K" * 32)
    await hook.async_on_customer_budget_event(event)

    def receipt() -> CustomerDelivery:
        return CustomerDelivery.model_validate_json(pipe.lpush.call_args.args[1])

    assert receipt().status == "unconfigured"
    monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_URL", "https://test.invalid/callback")
    requests: list[httpx.Request] = []

    def callback(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert (
            request.headers["x-gateway-signature"]
            == "sha256=" + hmac.digest(b"K" * 32, request.content, "sha256").hex()
        )
        return httpx.Response(503 if len(requests) == 1 else 200, text="sk-do-not-release")

    original = httpx.AsyncClient

    def fake(**kwargs: Any) -> httpx.AsyncClient:
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return original(transport=httpx.MockTransport(callback), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake)
    await hook.async_on_customer_budget_event(event)
    assert requests[0].headers["idempotency-key"] == requests[1].headers["idempotency-key"]
    assert receipt().status == "delivered" and receipt().attempts == 2
    assert not any(
        v in receipt().model_dump_json() for v in ["sk-do-not-release", "https://", "KKKK"]
    )
