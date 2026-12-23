"""路由运行态的只读探针与缓存隔离。依赖代理已验证的身份，不从请求正文取租户。"""

import asyncio
import hmac
import json
import logging
import os
import time
from typing import Any

import litellm
from fastapi import APIRouter, HTTPException, Request
from litellm.router_api import ChangeSet
from litellm.router_utils.pre_call_checks.deployment_affinity_check import DeploymentAffinityCheck
from litellm.types.utils import BudgetConfig, PriorityReservationSettings

from gateway_ext import admission, cache_flights, circuit, harness, routing_capacity, traffic
from gateway_ext.billing import _reject
from gateway_ext.metrics import BILLING_CIRCUIT_OPEN
from gateway_ext.publisher import _shared_client
from gateway_ext.usage import token_principal
from gw_contracts.routing import (
    ADVANCED_CACHE,
    CACHE_PREFIX,
    ROUTER_REVISION,
    RUNTIME_FIELDS,
    cache_profiles,
    fingerprint,
)


def approved_profiles() -> dict[str, dict[str, Any]]:
    try:
        return cache_profiles(json.loads(os.getenv("GATEWAY_CACHE_PROFILES", "{}")))
    except (TypeError, ValueError):
        return {}


def _semantic_deployed() -> set[str]:
    """部署侧登记的租户授权。主体来自已验证的门户令牌，禁止请求自行声明。"""
    return {
        entry.strip()
        for entry in os.getenv("GATEWAY_SEMANTIC_CACHE_TENANTS", "").split(",")
        if entry.strip().startswith(("department:", "customer_org:"))
        and entry.strip().split(":", 1)[1] not in ("", "*")
    }


def _semantic_opt_ins(proxy: Any = None) -> set[str]:
    if proxy is None:
        import sys

        proxy = sys.modules.get("litellm.proxy.proxy_server")
    return _semantic_deployed() | {
        f"customer_org:{key}" for key in admission.config(proxy).semantic_customers
    }


def enforce(auth: Any, data: dict[str, Any], call_type: str) -> None:
    # 这些字段会在模型授权后改变候选集合，不能由客户端注入。
    if any(
        data.get(k)
        for k in (
            "context_window_fallbacks",
            "content_policy_fallbacks",
            "default_fallbacks",
            "routing_groups",
            "model_group_alias",
            "router_settings",
            "model_list",
            "specific_deployment",
            "fallbacks",
            "_router_weights",
        )
    ):
        raise _reject(400, "invalid_request_error", "不可覆盖网关路由")
    for key in (
        "preset_cache_key",
        "cache_key",
        "cache_hit",
        "cache_control",
        "caching",
        "cache_groups",
        "caching_groups",
        "redis_namespace",
        "routing_strategy",
        "max_fallbacks",
    ):
        data.pop(key, None)
    for key in ("litellm_params", "metadata", "litellm_metadata"):
        details = data.get(key)
        if isinstance(details, dict):
            for field in (
                "cache_hit",
                "preset_cache_key",
                "cache_key",
                "redis_namespace",
                "caching_groups",
            ):
                details.pop(field, None)

    options = data.pop("cache", None)
    if litellm.cache is None:
        return
    data["cache"] = {"no-store": True, "no-cache": True, "use-cache": False}
    # 下游客户共用应用令牌，即使容量不足、未能创建原生记录也禁止共享缓存。
    from gateway_ext.downstream import is_customer_call

    if is_customer_call() or getattr(auth, "customer_hierarchy", None):
        return
    # 仅限显式选择的单轮文本对话。禁止多轮、工具、流式、非门户身份和匿名共享。
    meta = getattr(auth, "metadata", None)
    owner = token_principal(meta) if isinstance(meta, dict) else None
    messages = data.get("messages")
    namespace = getattr(litellm.cache, "namespace", None)
    if (
        not owner
        or not isinstance(meta, dict)
        or not isinstance(namespace, str)
        or not namespace.startswith(CACHE_PREFIX)
        or getattr(litellm.cache, "type", None) not in ("local", "redis", *ADVANCED_CACHE)
        or "acompletion" not in (getattr(litellm.cache, "supported_call_types", None) or ())
        or call_type not in ("completion", "acompletion")
        or not isinstance(options, dict)
        or options.get("use-cache") is not True
        or options.get("no-cache")
        or options.get("no-store")
        or not isinstance(messages, list)
        or len(messages) != 1
        or not isinstance(messages[0], dict)
        or messages[0].get("role") != "user"
        or not isinstance(messages[0].get("content"), str)
        or not messages[0]["content"].strip()
        or set(messages[0]) != {"role", "content"}
        or any(
            data.get(k)
            for k in ("tools", "functions", "stream", "extra_body", "previous_response_id")
        )
    ):
        return
    backend = litellm.cache.type
    if backend in ADVANCED_CACHE:
        if (
            backend.endswith("-semantic")
            and f"{owner[0].value}:{owner[1]}" not in _semantic_opt_ins()
        ):
            return
        profile = approved_profiles().get(backend)
        if not profile or not namespace.endswith("-" + fingerprint(profile)[:16]):
            return
        # 对象和向量后端可能没有物理 TTL。分时隔离约束可读取时间，另需存储生命周期。
        ttl = getattr(litellm.cache, "ttl", None)
        if not isinstance(ttl, (int, float)) or not 0 < ttl <= 86400:
            return
        namespace += ":" + str(int(time.time() // ttl))
    scope = fingerprint(
        [owner[0].value, owner[1], meta["token_id"], data.get("model"), data.get("user")]
    )
    data["cache"] = {"namespace": f"{namespace}:{scope}", "use-cache": True}


def sync_checks(proxy: Any) -> None:
    """1.113.3 的 settings 热更新忽略供应商预算，关闭亲和也不会移除既有回调。

    只读代理已同步到本进程的配置。沿用原生限额回调和计数器，绝不重建整台 Router。
    """
    ls = getattr(proxy.proxy_config, "litellm_settings", None)
    if ls is not None and ls.source("priority_reservation_settings") == "db":
        settings = PriorityReservationSettings.model_validate(
            ls.get("priority_reservation_settings")
        )
        if litellm.priority_reservation_settings != settings:
            litellm.priority_reservation_settings = settings
    store = proxy.proxy_config.router_settings
    router = proxy.llm_router
    if router is None or store.source("optional_pre_call_checks") != "db":
        return
    checks = store.get("optional_pre_call_checks")
    if not isinstance(checks, list) or not set(checks) <= {
        "session_affinity",
        "enforce_model_rate_limits",
    }:
        return
    if "session_affinity" not in checks:
        for cb in litellm.callbacks or []:
            if isinstance(cb, DeploymentAffinityCheck):
                cb.enable_session_id_affinity = False
    if store.source("provider_budget_config") != "db":
        return
    requested = store.get("provider_budget_config")
    if not isinstance(requested, dict) or any(
        not isinstance(value, dict)
        or value.get("time_period") != "1d"
        or not isinstance(value.get("budget_limit"), (float, int))
        or value["budget_limit"] <= 0
        for value in requested.values()
    ):
        return
    active = router.settings().provider_budget_config or {}
    limiter = router.registry().plugins("budget_limiter")
    if (
        set(requested) == set(active)
        and all(
            getattr(active[k], "max_budget", None) == v["budget_limit"]
            for k, v in requested.items()
        )
        and (
            (not requested and limiter is None)
            or (limiter is not None and (limiter.provider_budget_config or {}) == active)
        )
    ):
        return
    budgets = {
        k: BudgetConfig(max_budget=v["budget_limit"], budget_duration="1d")
        for k, v in requested.items()
    }
    router.apply(
        ChangeSet(
            assign={"provider_budget_config": budgets},
            settings={"optional_pre_call_checks": [*checks, "router_budget_limiting"]},
        )
    )
    if limiter is not None:
        # 已存在时 Router 保留旧实例，需要把新上限同步到执行过滤的对象。
        limiter.provider_budget_config = budgets
        limiter._init_provider_budgets()


async def refresh_revision(proxy: Any, previous: bytes | None) -> bytes | None:
    if not os.getenv("GATEWAY_VALKEY_URL"):
        return previous
    async with asyncio.timeout(0.5):
        revision = await _shared_client().get(ROUTER_REVISION)
    if isinstance(revision, str):
        revision = revision.encode()
    if revision and revision != previous and proxy.prisma_client is not None:
        await proxy.proxy_config.add_deployment(
            prisma_client=proxy.prisma_client, proxy_logging_obj=proxy.proxy_logging_obj
        )
        return bytes(revision) if isinstance(revision, bytes) else str(revision).encode()
    return previous


async def watch(proxy: Any) -> None:
    previous = None
    while True:
        try:
            previous = await refresh_revision(proxy, previous)
        except Exception:
            logging.getLogger(__name__).warning(
                "router revision unavailable; retaining active policy"
            )
        try:
            sync_checks(proxy)
        except Exception:
            logging.getLogger(__name__).warning("router policy not applied; check runtime status")
        await asyncio.sleep(1)


async def runtime(router: Any, proxy: Any = None) -> dict[str, Any]:
    settings = router.settings()
    values = dict(settings.as_dict())
    values["content_policy_fallbacks"] = settings.content_policy_fallbacks or []
    if values.get("routing_strategy") == "latency-based-routing":
        args = values.get("routing_strategy_args") or {}
        values["routing_strategy_args"] = {
            "lowest_latency_buffer": args.get("lowest_latency_buffer")
        }
    if proxy and (limits := admission.config(proxy)).model_dump(exclude_defaults=True):
        values.setdefault("routing_strategy_args", {})["gw_limits"] = limits.runtime()
    callbacks = litellm.callbacks or []
    cache = litellm.cache
    ids = router.registry().names(kind="ids")
    cooldowns = await router.health().cooldowns.async_get_active_cooldowns(ids, None)
    affinity = [
        cb
        for cb in callbacks
        if isinstance(cb, DeploymentAffinityCheck) and cb.enable_session_id_affinity
    ]
    consent = sorted(_semantic_opt_ins(proxy))
    circuits = None
    if proxy and admission.config(proxy).breaker_percent:
        try:
            circuits = await circuit.status(list(ids))
        except Exception:
            logging.getLogger(__name__).warning("channel circuit state unavailable")
    return {
        "circuits": circuits,
        "affinity_shared": all(cb.pins.has_redis for cb in affinity) if affinity else None,
        "affinity_ttl": min(cb.ttl_seconds for cb in affinity) if affinity else None,
        "traffic": traffic.summary(),
        "harness": harness.summary(),
        "waiting": int(next(iter(admission.QUEUE.collect())).samples[0].value),
        "semantic_opt_ins": len(consent),
        "semantic_deployed_opt_ins": len(_semantic_deployed()),
        "semantic_metrics": vars(cache_flights.metrics).copy(),
        "semantic_consent_revision": fingerprint(consent),
        "billing_circuit_open": bool(next(iter(BILLING_CIRCUIT_OPEN.collect())).samples[0].value),
        "fields": {k: fingerprint(values[k]) for k in RUNTIME_FIELDS if k in values},
        "preflight": settings.enable_pre_call_checks is True,
        "session_affinity": any(
            getattr(c, "enable_session_id_affinity", False) is True for c in callbacks
        ),
        "enforce_limits": any(type(c).__name__ == "ModelRateLimitingCheck" for c in callbacks),
        "budget_active": bool(settings.provider_budget_config),
        "cooldowns": [item[0] for item in cooldowns],
        "cache_enabled": bool(settings.cache_responses and cache and cache.supported_call_types),
        "cache": fingerprint(
            {
                k: getattr(cache, k, None)
                for k in (
                    "type",
                    "mode",
                    "ttl",
                    "supported_call_types",
                    "namespace",
                    "max_messages",
                )
            }
        )
        if cache
        else None,
        "cache_profiles": approved_profiles(),
        "redis_ready": bool(os.environ.get("REDIS_HOST") or os.environ.get("REDIS_URL")),
    }


def endpoints(proxy: Any, *, dynamic_type: type[Any] | None = None) -> APIRouter:
    routes = APIRouter()

    def require_admin(request: Request) -> None:
        # 管理平面与 LiteLLMAdmin 使用同一服务凭据；普通代理令牌不能读运行状态。
        master = os.environ.get("LITELLM_MASTER_KEY")
        auth = request.headers.get("authorization", "")
        if not master or not hmac.compare_digest(auth.encode(), f"Bearer {master}".encode()):
            raise HTTPException(403, "forbidden")

    @routes.post("/gw/moderation/probe", include_in_schema=False)
    async def moderation_probe(request: Request) -> dict[str, int]:
        from gateway_ext.content_screening import probe

        require_admin(request)
        try:
            return await probe()
        except Exception:
            raise HTTPException(503, "外审探测未通过") from None

    @routes.get("/gw/routing/runtime", include_in_schema=False)
    async def status(request: Request) -> dict[str, Any]:
        require_admin(request)
        if proxy.llm_router is None:
            raise HTTPException(503, "router unavailable")
        result = await runtime(proxy.llm_router, proxy)
        current = litellm.priority_reservation_settings or PriorityReservationSettings()
        settings = proxy.proxy_config
        cap = getattr(proxy, "general_settings", {}).get("global_max_parallel_requests")
        cache = litellm.cache
        backend = getattr(cache, "type", None)
        result.update(
            {
                "global_limit": cap,
                "in_flight": await routing_capacity.in_flight() if cap else None,
                "limit_source": settings.settings.source("global_max_parallel_requests")
                if hasattr(settings, "settings")
                else "unset",
                "dynamic_source": settings.litellm_settings.source("priority_reservation_settings")
                if hasattr(settings, "litellm_settings")
                else "unset",
                "dynamic_loaded": any(
                    (dynamic_type is not None and isinstance(c, dynamic_type))
                    or c == "dynamic_rate_limiter_v3"
                    for c in litellm.callbacks or []
                ),
                "dynamic_settings": fingerprint(current),
                "cache_type": backend
                if backend
                in (
                    "local",
                    "redis",
                    "s3",
                    "gcs",
                    "redis-semantic",
                    "valkey-semantic",
                    "qdrant-semantic",
                )
                else None,
                "cache_ttl": getattr(cache, "ttl", None),
                "cache_isolated": bool(
                    cache
                    and str(cache.namespace).startswith(CACHE_PREFIX)
                    and cache.mode == "default_off"
                    and cache.max_messages == 1
                ),
            }
        )
        return result

    return routes
