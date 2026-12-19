"""路由管理。真实 PG、HTTP 权限、版本争用、配置漂移和失败恢复。"""

from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM

from portal_api.routing_policy import RouteDeployment, RoutingPolicy

PATH = "/api/v1/routing"


async def test_projection_access_isolation_and_restore(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    reader = idp.headers("reader", ["auditor"])
    for denied in (idp.customer_headers("admin"), idp.headers("none")):
        assert (await client.get(PATH, headers=denied)).status_code == 403
    for model in ("one", "two", "exp/hidden"):
        r = await client.post(
            "/api/v1/channels",
            headers=admin,
            json={
                "name": model.split("/")[-1],
                "model": model,
                "provider": "openai",
                "upstream_model": "upstream-name",
                "compliance_level": "internal_experiment" if "/" in model else "official",
                "priority": 2,
                "rpm": 123,
            },
        )
        assert r.status_code == 201, r.text
    litellm.router_settings["default_litellm_params"] = {"api_key": "sk-must-never-return"}
    response = await client.get(PATH, headers=reader)
    assert (
        "sk-must" not in response.text
        and "hidden" not in response.text
        and "upstream-name" not in response.text
    )
    start = response.json()
    assert start["state"] == "new" and len(start["deployments"]) == 2
    assert start["deployments"][0]["order"] == 3 and start["deployments"][0]["rpm"] == 123
    policy = start["policy"] | {
        "sticky": True,
        "global_limit": 18,
        "dynamic": True,
        "borrow": ["team"],
        "split": ["key"],
        "saturation": 80,
        "cache_plan": "s3",
        "cache": "redis",
        "groups": [{"name": "smart", "members": ["one", "two"], "strategy": "priority"}],
        "fallback": [{"source": "one", "targets": ["two"], "kind": "context_window_fallbacks"}],
        "retry_rules": [{"error": "TimeoutErrorRetries", "count": 3, "model": "one"}],
        "budgets": [{"provider": "openai", "daily": 5}],
    }
    body = {"previous": 0, "observed": start["observed"], "note": "首次发布", "policy": policy}
    assert (await client.put(PATH, headers=reader, json=body)).status_code == 403
    response = await client.put(PATH, headers=admin, json=body)
    assert response.status_code == 200, response.text
    assert "sk-must" not in response.text
    saved = response.json()
    assert (
        saved["state"] == "matched" and saved["revision"] > 0 and saved["spend"][0]["spend"] == 0.5
    )
    assert litellm.router_settings["routing_groups"][0]["model_priorities"] == {"one": 1, "two": 2}
    assert litellm.router_settings["context_window_fallbacks"] == [{"one": ["two"]}]
    assert litellm.router_settings["model_group_retry_policy"] == {
        "one": {"TimeoutErrorRetries": 3}
    }
    assert saved["active_limit"] == 18
    assert saved["cache_backend"] == "redis" and saved["policy"]["cache_plan"] == "s3"
    assert litellm.priority["saturation_threshold"] == 0.8
    assert litellm.priority["model_limit_borrowing_config"]["borrow_idle_capacity"] == ["team"]
    assert litellm.cache_settings["mode"] == "default_off"
    assert (await client.put(PATH, headers=admin, json=body)).status_code == 409
    body.update(previous=saved["revision"], observed=saved["observed"], policy=start["policy"])
    litellm.router_settings["timeout"] = 599
    assert (await client.put(PATH, headers=admin, json=body)).status_code == 409
    drift = (await client.get(PATH, headers=admin)).json()
    assert drift["state"] == "drift" and "timeout" in drift["differences"]
    body.update(observed=drift["observed"])
    litellm.fail_next["/config/update"] = 503
    partial = (await client.put(PATH, headers=admin, json=body)).json()
    assert partial["state"] == "unavailable" and partial["revision"] > saved["revision"]
    assert partial["issues"] and partial["differences"]
    body.update(previous=partial["revision"], observed=partial["observed"])
    reverted = (await client.put(PATH, headers=admin, json=body)).json()
    assert reverted["state"] == "matched" and not litellm.cache_settings["supported_call_types"]
    restored = (
        await client.put(
            PATH,
            headers=admin,
            json={
                "previous": reverted["revision"],
                "observed": reverted["observed"],
                "note": "恢复旧版",
                "restore": saved["revision"],
            },
        )
    ).json()
    assert restored["revision"] > reverted["revision"] and restored["policy"] == policy
    assert restored["state"] == "matched"


async def test_routing_fail_closed(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    received = (await client.get(PATH, headers=admin)).json()
    body = {
        "previous": 0,
        "note": "发布",
        "policy": received["policy"],
        "observed": received["observed"],
    }
    for invalid in (
        {"global_limit": -1},
        {"saturation": 101},
        {"cache_plan": "http://bad.example"},
        {"borrow": ["anything"]},
        {"multiple": 0.2},
        {"timeout": 0},
        {"allowed_fails": -1},
        {"retries": 6},
        {"cache_ttl": 0},
        {"cache": "redis-semantic"},
        {"strategy": "custom"},
        {"extra": {"api_key": "foo"}},
        {"groups": [{"name": "test", "members": ["exp/secret"], "strategy": "least-busy"}]},
        {"fallback": [{"source": "alpha", "kind": "fallbacks", "targets": ["exp/beta"]}]},
    ):
        r = await client.put(PATH, headers=admin, json=body | {"policy": invalid})
        assert r.status_code == 422, r.text
    for path in ("/cache/settings", "/router/settings", "/gw/routing/runtime"):
        litellm.fail_next[path] = 500
        assert (await client.put(PATH, headers=admin, json=body)).status_code == 503
    litellm.router_settings["enable_pre_call_checks"] = False
    assert (await client.put(PATH, headers=admin, json=body)).status_code == 503
    assert (await client.get(PATH, headers=admin)).json()["revision"] == 0


@pytest.mark.parametrize(
    "policy",
    [
        {
            "fallback": [
                {"source": "a", "targets": ["b"], "kind": "fallbacks"},
                {"source": "b", "targets": ["a"], "kind": "content_policy_fallbacks"},
            ]
        },
        {
            "groups": [
                {"name": n, "strategy": "simple-shuffle", "members": ["a"]} for n in ["foo", "bar"]
            ]
        },
        {"sticky": True, "strategy": "usage-based-routing"},
        {"weighted": True, "strategy": "least-busy"},
        {"groups": [{"name": "alpha", "strategy": "priority", "members": ["a", "e"]}]},
    ],
)
def test_routing_check(policy: dict[str, Any]) -> None:
    deployments = [
        RouteDeployment.model_validate(
            dict(
                name="model-" + model,
                model=model,
                provider="openai",
                kind="embedding" if model == "e" else "large_chat",
                order=1,
                weight=1,
                rpm=None,
                tpm=None,
                context=None,
                ready=True,
                cooldown=None,
            )
        )
        for model in "abe"
    ]
    with pytest.raises(ValueError):
        RoutingPolicy.model_validate(policy).check(deployments)


async def test_advanced_cache_requires_deployment_registration(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    admin = idp.headers("owner", ["platform_admin"])

    async def submit_cache(name: str, code: int) -> dict[str, Any]:
        current = (await client.get(PATH, headers=admin)).json()
        response = await client.put(
            PATH,
            headers=admin,
            json=dict(
                previous=current["revision"],
                observed=current["observed"],
                note="缓存隔离验证",
                policy=dict(cache=name, cache_plan=name, similarity=93),
            ),
        )
        assert response.status_code == code, response.text
        return dict(response.json())

    await submit_cache("s3", 409)
    litellm.profiles = {
        "s3": {"store": "test-s3"},
        "gcs": {"store": "test-gcs", "api_key": "do-not-copy"},
    }
    await submit_cache("gcs", 409)
    litellm.profiles["gcs"] = {"store": "test-gcs"}
    for backend in ("redis-semantic", "valkey-semantic", "qdrant-semantic"):
        litellm.profiles[backend] = {"store": "chat-index", "model": "gw-embed"}
    litellm.profiles["qdrant-semantic"]["dimensions"] = 1024
    for name in litellm.profiles:
        saved = await submit_cache(name, 200)
        assert saved["state"] == "matched" and saved["cache_backend"] == name
        params = litellm.cache_settings
        if "semantic" in name:
            assert (
                params["similarity_threshold"] == 0.93
                and params["semantic_cache_scope"] == "end_user"
            )
            assert params[name.replace("-", "_") + "_cache_embedding_model"] == "gw-embed"
        else:
            assert params[name + "_bucket_name"] == "test-" + name
