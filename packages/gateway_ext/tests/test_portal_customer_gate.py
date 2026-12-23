import json
import os
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import redis.asyncio as redis
from fastapi import FastAPI, Request
from litellm.proxy._types import ProxyException

from gateway_ext import downstream
from gateway_ext.billing import Reserver
from gw_contracts.billing_state import AccountState
from gw_contracts.customer_management import (
    AUTH_PREFIX,
    ISOLATION,
    PENDING,
    RECEIPTS,
    PortalBudgetEvent,
    PortalIdentity,
    attribution,
)
from gw_contracts.downstream import CustomerDelivery
from gw_contracts.events import CUSTOMER_ORG_FIELD
from gw_contracts.litellm_admin import hash_key
from gw_contracts.price_snapshot import PriceSnapshot


async def test_both_attribution_headers_never_reach_litellm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mapped = PortalIdentity(
        org=str(uuid4()),
        token=str(uuid4()),
        member=str(uuid4()),
        alias="org6",
        member_alias="alice",
        team="support",
    )
    digest = hash_key("sk-test-key")
    store = AsyncMock()
    store.get.side_effect = lambda k: (
        mapped.model_dump_json() if k == AUTH_PREFIX + digest else None
    )
    monkeypatch.setattr(downstream, "_shared_client", lambda: store)
    auth = SimpleNamespace(
        team_id="org-" + mapped.org,
        metadata={
            "kind": "customer",
            CUSTOMER_ORG_FIELD: mapped.org,
            "member_id": mapped.member,
            "token_id": mapped.token,
        },
    )
    app = FastAPI()
    app.add_middleware(downstream.CustomerGate)

    @app.post("/chat")
    async def infer(request: Request) -> bool:
        assert not any("customer-" in h for h in request.headers)
        downstream.check_customer(auth)
        return attribution.get() == mapped

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for prefix in ("x-litellm-customer-", "x-shuheng-customer-"):
            headers = {
                "authorization": "Bearer sk-test-key",
                prefix + "org-alias": "org6",
                prefix + "member-id": "alice",
                prefix + "team-id": "support",
            }
            assert (await client.post("/chat", headers=headers)).json() is True
            assert attribution.get() is None
            for change in [
                {"authorization": "Bearer sk-other"},
                {prefix + "member-id": "bob"},
                {prefix + "member-id": ""},
                {prefix + "team-id": "other"},
                {prefix + "org-alias": "cross"},
            ]:
                assert (await client.post("/chat", headers=headers | change)).status_code == 403
            auth.team_id = "org-other"
            with pytest.raises(ProxyException):
                await client.post("/chat", headers=headers)
            auth.team_id = "org-" + mapped.org
        assert store.lpush.call_args.args[0] == ISOLATION
        assert "sk-" not in store.lpush.call_args.args[1]


async def test_proxy_errors_and_signed_budget_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    client = redis.from_url(os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15"))
    try:
        await client.ping()
    except (OSError, redis.ConnectionError):
        await client.aclose()
        if os.getenv("WORKER_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip("Valkey 未运行")
    monkeypatch.setattr(downstream, "_shared_client", lambda: client)
    org, member = str(uuid4()), str(uuid4())
    auth = SimpleNamespace(
        metadata={
            "kind": "customer",
            CUSTOMER_ORG_FIELD: org,
            "member_id": member,
            "token_id": str(uuid4()),
        }
    )
    reserver = Reserver(client)
    snap = PriceSnapshot(
        version=1,
        sell={
            "tiers": {
                "standard": {"chat": {"currency": "CNY", "input": 1_000_000, "output": 2_000_000}}
            },
            "exclusive": {},
        },
    )
    monkeypatch.setattr(reserver, "_price_snapshot", AsyncMock(return_value=snap))
    monkeypatch.setattr(reserver, "_backlog_ok", AsyncMock(return_value=True))
    state = reserver._billing()
    rule = {
        "cap": 1,
        "spent": 0,
        "period": "daily",
        "version": 1,
        "webhook": True,
        "reset": 0,
        "field": "today",
        "rpm": 0,
        "tpm": 0,
    }
    for rpm, tpm, expected in [
        (0, 0, "customer_budget_exceeded"),
        (0, 1, "customer_rate_exceeded"),
    ]:
        await state.resync(
            org,
            AccountState("active", 0, 100_000, 0, 0),
            customer={"rules": {member: rule | {"rpm": rpm, "tpm": tpm}}},
        )
        with pytest.raises(ProxyException) as exc:
            await reserver.reserve(auth, {"model": "chat", "max_tokens": 100})
        assert exc.value.type == expected
    event = next(
        v for v in await client.zrange(PENDING, 0, -1) if isinstance(v, bytes) and org.encode() in v
    )
    assert PortalBudgetEvent.model_validate_json(event).budget_micros == 1
    monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_URL", "https://local.invalid/callback")
    monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_SECRET", "s" * 32)
    requests = []

    def callback(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        assert "x-gateway-signature" in req.headers
        assert json.loads(req.content)["entity_id"] == member
        return httpx.Response(204)

    original = httpx.AsyncClient

    def fake(**kwargs: Any) -> httpx.AsyncClient:
        return original(transport=httpx.MockTransport(callback), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake)
    await client.zadd(PENDING, {event: time.time() - 1})
    assert await downstream.dispatch_portal_event()
    assert len(requests) == 1 and not await client.zscore(PENDING, event)
    receipt = CustomerDelivery.model_validate_json(await client.lindex(RECEIPTS, 0) or b"")
    assert receipt.entity_id == member and receipt.status == "delivered"
    await client.aclose()


async def test_signed_digest_delivery_deduplicated(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime, timedelta

    from gw_contracts import digest

    client = redis.from_url(os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15"))
    try:
        await client.ping()
    except (OSError, redis.ConnectionError):
        await client.aclose()
        if os.environ.get("WORKER_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip("Valkey 未运行")
    monkeypatch.setattr(downstream, "_shared_client", lambda: client)
    monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_URL", "https://local.invalid/digest")
    monkeypatch.setenv("GATEWAY_CUSTOMER_WEBHOOK_SECRET", "q" * 32)
    messages = []

    def collect(req: httpx.Request) -> httpx.Response:
        assert "x-gateway-signature" in req.headers
        assert "idempotency-key" in req.headers
        assert json.loads(req.content)["spend_micros"] == 1000000
        messages.append(req)
        return httpx.Response(204)

    original = httpx.AsyncClient

    def fake(**kwargs: Any) -> httpx.AsyncClient:
        return original(transport=httpx.MockTransport(collect), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", fake)
    event = digest.DigestEvent(
        id=uuid4(),
        org=uuid4(),
        event="billing_digest",
        period="2026-11",
        spend_micros=1000000,
        budget_micros=None,
        threshold=None,
        expires=datetime.now(UTC) + timedelta(days=2),
    )
    receipt = digest.RECEIPT + str(event.id)
    try:
        for _ in range(2):
            await client.zadd(digest.PENDING, {event.model_dump_json(): 0})
            assert await downstream.dispatch_digest()
        assert len(messages) == 1
        assert (
            digest.DigestResult.model_validate_json(await client.get(receipt) or b"").status
            == "delivered"
        )
    finally:
        await client.delete(receipt)
        await client.aclose()
