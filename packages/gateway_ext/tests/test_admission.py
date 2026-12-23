"""独立测试库中的真实多任务并发。禁止共享业务 key 和清库。"""

import asyncio
import ipaddress
import os
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
import redis.asyncio as redis
from litellm.proxy._types import ProxyException
from litellm.router import Router

from gateway_ext import admission, project_budget
from gateway_ext.hooks import GatewayHooks
from gw_contracts.admission import AdmissionLimits, ProjectLimit, ScopeLimit


def _db() -> Any:
    if not os.getenv("WORKER_TEST_VALKEY_URL"):
        pytest.skip("需要独立 Valkey")
    return redis.from_url(os.environ["WORKER_TEST_VALKEY_URL"])


@pytest.mark.parametrize("scope", ["tenant", "key", "ip", "model"])
async def test_shared_concurrency_queue_and_rate(
    monkeypatch: pytest.MonkeyPatch, scope: Any
) -> None:
    cache = _db()
    monkeypatch.setattr(admission, "_shared_client", lambda: cache)
    uid = uuid.uuid4().hex
    auth = SimpleNamespace(metadata={"kind": "internal", "token_id": uid, "department_id": uid})
    data = {
        "model": uid,
        "metadata": {"requester_ip_address": str(ipaddress.IPv6Address(int(uid, 16)))},
    }
    limits = AdmissionLimits(scopes=[ScopeLimit(scope=scope, rpm=2, tpm=10, parallel=1)])
    try:
        # 限流按 Valkey 自然分钟重置，三个请求必须在相同窗口内才可断言超额。
        seconds, micros = await cache.time()
        remaining = 60 - seconds % 60 - micros / 1_000_000
        if remaining < 2:
            await asyncio.sleep(remaining + 0.05)
        await admission.acquire(limits, auth, data, 5)
        with pytest.raises(ProxyException) as err:
            await asyncio.create_task(admission.acquire(limits, auth, data, 1))
        assert err.value.type == f"rate_limit_{scope}_parallel"

        async def wait() -> None:
            await admission.acquire(limits.model_copy(update={"wait_ms": 500}), auth, data, 5)
            await admission.release()

        waiting = asyncio.create_task(wait())
        await asyncio.sleep(0.06)
        assert not waiting.done()
        await admission.release()
        await waiting
        with pytest.raises(ProxyException) as err:
            await admission.acquire(limits, auth, data, 1)
        assert err.value.type == f"rate_limit_{scope}_rpm"
        limits.scopes[0].rpm = 0
        with pytest.raises(ProxyException) as err:
            await admission.acquire(limits, auth, data, 1)
        assert err.value.type == f"rate_limit_{scope}_tpm"
    finally:
        await cache.aclose()


async def test_project_reserve_with_trusted_identity_and_actual_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = _db()
    project = uuid.uuid4()
    monkeypatch.setattr(project_budget, "_shared_client", lambda: cache)
    from unittest.mock import AsyncMock

    limits = AdmissionLimits(projects=[ProjectLimit(project=project, daily_micros=120)])
    router = Router(
        model_list=[
            {
                "model_name": "sample",
                "model_info": {"id": "alpha", "gw_model_kind": "small_chat"},
                "litellm_params": {
                    "model": "openai/gpt-4o-mini",
                    "api_key": "unused",
                    "input_cost_per_token": 0.000001,
                    "output_cost_per_token": 0.000002,
                },
            }
        ],
        routing_strategy_args={"gw_limits": limits.model_dump(mode="json")},
    )
    hooks = GatewayHooks(reserver=AsyncMock())
    hooks.proxy = SimpleNamespace(llm_router=router)
    auth = SimpleNamespace(
        metadata={
            "kind": "internal",
            "token_id": "test",
            "project_id": str(project),
            "department_id": "dep",
        }
    )
    deployment = {"model_info": {"id": "alpha"}}
    base = {"model": "sample", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 20}

    async def attempt() -> Any:
        await hooks.async_pre_call_hook(
            auth, None, base | {"metadata": {"project_id": "unlimited"}}, "acompletion"
        )
        await hooks.async_pre_call_deployment_hook(deployment.copy(), None)
        return hooks.project.get()

    try:
        selected = await attempt()
        assert selected and selected.hold is not None
        daily = selected.hold[0]
        assert 0 <= await selected.remaining() < 50
        with pytest.raises(ProxyException) as blocked:
            await asyncio.create_task(attempt())
        assert blocked.value.type == "project_budget_exceeded"
        response = SimpleNamespace(usage={"prompt_tokens": 3, "completion_tokens": 2})
        await hooks.async_post_call_success_deployment_hook({}, response, None)
        await selected.settle(response)
        assert await cache.hget(daily, "spent") == b"7"
        assert await selected.remaining() == 94
        await attempt()
        with pytest.raises(ProxyException) as missing:
            await selected.reserve({"model_info": {"id": "unpriced"}})
        assert missing.value.type == "project_cost_unknown"
    finally:
        await cache.aclose()
