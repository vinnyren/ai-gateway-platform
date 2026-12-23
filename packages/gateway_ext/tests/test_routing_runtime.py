"""离线验证固定版本的路由回调、缓存隔离与运行回读。"""

from types import SimpleNamespace
from typing import Any

import httpx
import litellm
import pytest
from fastapi import FastAPI
from litellm.caching.caching import Cache, CacheMode
from litellm.proxy._types import ProxyException
from litellm.proxy.config_resolvers import SettingsStore
from litellm.router import Router
from litellm.router_api import ChangeSet
from litellm.types.caching import LiteLLMCacheType

from gateway_ext.routing_policy import endpoints, enforce, runtime, sync_checks
from gw_contracts.routing import fingerprint

MESSAGE = {"role": "user", "content": "same request"}


def test_cache_scope_from_verified_identity_only(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = Cache(
        type=LiteLLMCacheType.LOCAL,
        namespace="gw-exact-v1-15",
        mode=CacheMode.default_off,
        ttl=60,
        supported_call_types=["acompletion"],
        max_messages=1,
    )
    monkeypatch.setattr(litellm, "cache", cache)

    def key(team: str, token: str, **params: Any) -> str | None:
        data: dict[str, Any] = {
            "model": "test",
            "messages": [MESSAGE],
            "cache": {"namespace": "shared", "use-cache": True},
            "metadata": {"redis_namespace": "shared"},
            "cache_key": "shared",
            "litellm_params": {"preset_cache_key": "shared"},
            **params,
        }
        auth = SimpleNamespace(
            metadata={"kind": "internal", "department_id": team, "token_id": token}
        )
        enforce(auth, data, "completion")
        assert "cache_key" not in data and "preset_cache_key" not in data["litellm_params"]
        if not cache.should_use_cache(**data):
            return None
        return cache.get_cache_key(**data)

    a = key("team-a", "key-a")
    assert a and a.startswith("gw-exact-v1-15:") and a == key("team-a", "key-a")
    assert a != key("team-a", "key-b") and a != key("team-b", "key-a")
    assert a != key("team-a", "key-a", model="model-b")
    assert not key("team-a", "") and not key("team-a", "key-a", cache={})
    for extra in (
        {"stream": True},
        {"tools": ["tool"]},
        {"messages": [MESSAGE, MESSAGE]},
        {"cache": {"use-cache": True, "no-store": True}},
    ):
        assert key("team-a", "key-a", **extra) is None
    for field in (
        "context_window_fallbacks",
        "model_group_alias",
        "content_policy_fallbacks",
        "fallbacks",
    ):
        with pytest.raises(ProxyException):
            enforce(None, {field: ["exp/private"]}, "completion")


async def test_budget_update_toggle_and_master_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm, "callbacks", [])
    store = SettingsStore("router_settings")
    router: Any = Router(model_list=[], enable_pre_call_checks=True)
    proxy = SimpleNamespace(llm_router=router, proxy_config=SimpleNamespace(router_settings=store))
    app = FastAPI()
    app.include_router(endpoints(proxy))
    monkeypatch.setenv("LITELLM_MASTER_KEY", "lab-test")
    for sticky, daily in ((True, 100), (False, 12), (False, 0)):
        config: dict[str, Any] = {
            "optional_pre_call_checks": ["session_affinity"] if sticky else [],
            "provider_budget_config": {"openai": {"time_period": "1d", "budget_limit": daily}}
            if daily
            else {},
            "routing_strategy": "latency-based-routing",
            "routing_strategy_args": {"lowest_latency_buffer": 0.25},
        }
        store.apply_db_row("router_settings", config)
        router.apply(ChangeSet(settings=config))
        sync_checks(proxy)
        sync_checks(proxy)
        limiter = router.registry().plugins("budget_limiter")
        if daily:
            assert router.settings().provider_budget_config["openai"].max_budget == daily
            assert limiter.provider_budget_config["openai"].max_budget == daily
        else:
            assert not limiter.provider_budget_config
        actual = await runtime(router)
        assert actual["session_affinity"] is sticky
        assert actual["fields"]["routing_strategy_args"] == fingerprint(
            config["routing_strategy_args"]
        )
        assert actual["budget_active"] is bool(daily)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://proxy"
    ) as c:
        path = "/gw/routing/runtime"
        assert (await c.get(path, headers={"Authorization": "Bearer ordinary"})).status_code == 403
        result = await c.get(path, headers={"Authorization": "Bearer lab-test"})
        assert result.status_code == 200 and result.json()["preflight"]
        assert "lab-test" not in result.text
        assert isinstance(result.json()["billing_circuit_open"], bool)
    limiter.retire()


async def test_capacity_lease_shared_and_released(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import os
    import uuid

    import redis.asyncio as redis

    from gateway_ext import routing_capacity as capacity

    client = redis.from_url(os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15"))
    try:
        await client.ping()
    except (OSError, redis.ConnectionError) as exc:
        await client.aclose()
        if os.environ.get("WORKER_REQUIRE_SERVICES") == "1":
            raise
        pytest.skip(f"Valkey 不可用：{exc}")
    monkeypatch.setattr(capacity, "KEY", f"test:inflight:{uuid.uuid4()}")
    monkeypatch.setattr(capacity, "_shared_client", lambda: client)
    proxy = SimpleNamespace(general_settings={"global_max_parallel_requests": 1})
    try:
        await client.zadd(capacity.KEY, {"expired": 1})
        await capacity.acquire(proxy)
        assert await capacity.in_flight() == 1
        with pytest.raises(ProxyException) as rejected:
            await asyncio.create_task(capacity.acquire(proxy))
        assert rejected.value.code == "429"
        await capacity.release()
        await capacity.release()
        assert await capacity.in_flight() == 0
    finally:
        await client.delete(capacity.KEY)
        await client.aclose()


async def test_disabled_capacity_bypasses_backend_and_enabled_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gateway_ext import routing_capacity as capacity

    def offline() -> None:
        raise ConnectionError

    monkeypatch.setattr(capacity, "_shared_client", offline)
    proxy = SimpleNamespace(general_settings={})
    await capacity.acquire(proxy)
    proxy.general_settings["global_max_parallel_requests"] = 1
    with pytest.raises(ProxyException) as rejected:
        await capacity.acquire(proxy)
    assert rejected.value.code == "503"


@pytest.mark.parametrize(
    "backend", ["s3", "gcs", "valkey-semantic", "qdrant-semantic", "redis-semantic"]
)
def test_registered_cache_scoped_by_token_and_ttl(
    backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from gateway_ext import routing_policy

    cfg: dict[str, Any] = {"store": "bucket"}
    if backend.endswith("-semantic"):
        cfg["model"] = "test-embedding"
    if backend == "qdrant-semantic":
        cfg["dimensions"] = 512
    instance = Cache(
        type=LiteLLMCacheType.LOCAL,
        namespace="gw-exact-v1-12-" + fingerprint(cfg)[:16],
        mode=CacheMode.default_off,
        ttl=60,
        supported_call_types=["acompletion"],
        max_messages=1,
    )
    state: Any = instance
    state.type = LiteLLMCacheType(backend)
    monkeypatch.setattr(litellm, "cache", instance)

    def key(name: str, customer: bool = False) -> str | None:
        data: dict[str, Any] = {
            "messages": [MESSAGE],
            "model": "test",
            "cache": {"use-cache": True},
        }
        enforce(
            SimpleNamespace(
                metadata={"kind": "internal", "department_id": "t", "token_id": name},
                customer_hierarchy=customer,
            ),
            data,
            "completion",
        )
        if data["cache"]["use-cache"] is not True:
            return None
        return instance.get_cache_key(**data)

    monkeypatch.delenv("GATEWAY_CACHE_PROFILES", raising=False)
    assert not key("one")
    monkeypatch.setenv("GATEWAY_CACHE_PROFILES", json.dumps({backend: cfg}))
    if backend.endswith("-semantic"):
        monkeypatch.delenv("GATEWAY_SEMANTIC_CACHE_TENANTS", raising=False)
        assert not key("one")
        monkeypatch.setenv("GATEWAY_SEMANTIC_CACHE_TENANTS", "customer_org:t,department:*")
        assert not key("one")
        monkeypatch.setenv("GATEWAY_SEMANTIC_CACHE_TENANTS", "department:t")
    monkeypatch.setattr(routing_policy, "time", SimpleNamespace(time=lambda: 10))
    a = key("one")
    assert a and a == key("one") and a != key("two") and not key("one", True)
    monkeypatch.setattr(routing_policy, "time", SimpleNamespace(time=lambda: 70))
    assert key("one") != a


async def test_session_affinity_shared_between_routers(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import uuid

    from litellm.router_utils.pre_call_checks.deployment_affinity_check import (
        DeploymentAffinityCheck,
    )

    url = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not url:
        pytest.skip("需要独立 Valkey")

    def replica() -> Any:
        monkeypatch.setattr(litellm, "callbacks", [])
        Router(
            model_list=[],
            redis_url=url,
            enable_pre_call_checks=True,
            optional_pre_call_checks=["session_affinity"],
            deployment_affinity_ttl_seconds=15,
        )
        return next(cb for cb in litellm.callbacks if isinstance(cb, DeploymentAffinityCheck))

    first, second = replica(), replica()
    assert first.pins is not second.pins and first.pins.has_redis and second.pins.has_redis
    session = str(uuid.uuid4())
    kwargs: dict[str, Any] = {
        "metadata": {
            "session_id": session,
            "user_api_key_hash": "trusted-one",
            "deployment_model_name": "chat",
        }
    }
    choices = [{"model_name": "chat", "model_info": {"id": i}} for i in ("a", "b")]
    await first.async_pre_call_deployment_hook({**kwargs, **choices[1]}, None)
    assert await second.async_filter_deployments("chat", choices, None, kwargs) == [choices[1]]
    assert await second.async_filter_deployments("chat", choices[:1], None, kwargs) == choices[:1]
    kwargs["metadata"]["user_api_key_hash"] = "trusted-two"
    assert await second.async_filter_deployments("chat", choices, None, kwargs) == choices


async def test_semantic_requests_wait_only_for_the_same_scope_and_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from gateway_ext import cache_flights
    from gateway_ext.http_contract import RequestContext, current

    cache = SimpleNamespace(type=LiteLLMCacheType.QDRANT_SEMANTIC)
    monkeypatch.setattr(litellm, "cache", cache)
    monkeypatch.setattr(cache_flights, "metrics", cache_flights.Metrics())
    monkeypatch.setattr(cache_flights, "_active", {})

    def question(scope: str, prompt: str) -> dict[str, Any]:
        return {
            "cache": {"use-cache": True, "namespace": scope},
            "messages": [{"role": "user", "content": prompt}],
        }

    leader = RequestContext()
    token = current.set(leader)
    await cache_flights.join(leader, question("a", "same"))
    assert leader.cache_flight
    for scope, text in [("b", "same"), ("a", "different")]:
        request = RequestContext()
        await cache_flights.join(request, question(scope, text))
        assert request.cache_flight and request.cache_flight.key
        request.cache_flight.finish(False)
    assert cache_flights.metrics.waited == 0
    same = question("a", "same")
    waiter = asyncio.create_task(cache_flights.join(RequestContext(), same))
    await asyncio.sleep(0)
    assert not waiter.done()
    monkeypatch.setattr(litellm, "cache", None)
    leader.cache_flight.finish(False)
    current.reset(token)
    await waiter
    assert cache_flights.metrics.waited == 1
    assert not same["cache"]["use-cache"]
    assert not cache_flights._active


async def test_semantic_wait_timeout_does_not_pretend_to_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gateway_ext import cache_flights
    from gateway_ext.http_contract import RequestContext

    monkeypatch.setattr(litellm, "cache", SimpleNamespace(type="qdrant-semantic"))
    monkeypatch.setattr(cache_flights, "_WAIT_SECONDS", 0.001)
    monkeypatch.setattr(cache_flights, "metrics", cache_flights.Metrics())
    monkeypatch.setattr(cache_flights, "_active", {})
    data = {"cache": {"use-cache": True, "namespace": "lab"}, "messages": [MESSAGE]}
    leader = RequestContext()
    waiter = RequestContext()
    await cache_flights.join(leader, data)
    await cache_flights.join(waiter, data)
    assert leader.cache_flight and waiter.cache_flight
    waiter.cache_flight.finish(False)
    assert cache_flights.metrics.timed_out == 1 and cache_flights.metrics.hits == 0
    leader.cache_flight.finish(False)
    assert not cache_flights._active


def test_semantic_customer_approval_and_withdrawal(monkeypatch: pytest.MonkeyPatch) -> None:
    from uuid import uuid4

    from gateway_ext.routing_policy import _semantic_opt_ins
    from gw_contracts.admission import AdmissionLimits

    uid = uuid4()
    monkeypatch.setenv("GATEWAY_SEMANTIC_CACHE_TENANTS", "department:infra,customer_org:*")
    policy = AdmissionLimits(semantic_customers=[uid])
    args = {"gw_limits": policy.runtime()}
    store = SimpleNamespace(source=lambda key: "db", get=lambda key: args)
    proxy = SimpleNamespace(proxy_config=SimpleNamespace(router_settings=store))
    assert _semantic_opt_ins(proxy) == {"department:infra", f"customer_org:{uid}"}
    args["gw_limits"] = AdmissionLimits().runtime()
    assert "semantic_customers" not in args["gw_limits"]
    assert _semantic_opt_ins(proxy) == {"department:infra"}
    with pytest.raises(ValueError):
        AdmissionLimits(semantic_customers=[uid, uid])
