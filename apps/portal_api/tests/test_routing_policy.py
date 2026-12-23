"""路由管理。真实 PG、HTTP 权限、版本争用、配置漂移和失败恢复。"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.models import CustomerOrg, UsageRecord
from portal_api.routing_policy import RouteDeployment, RoutingPolicy

PATH = "/api/v1/routing"


async def _publish(
    client: httpx.AsyncClient, idp: FakeIdP, headers: dict[str, str], json: dict[str, Any]
) -> httpx.Response:
    report = await client.post(PATH + "/simulate", headers=headers, json=json)
    if report.status_code != 200:
        return report
    ref = {"simulation_id": report.json()["simulation_id"]}
    response = await client.post(PATH + "/submit", headers=headers, json=ref)
    assert response.status_code == 200, response.text
    assert report.json() in response.json()["pending"]
    reviewer = idp.headers("checker", ["platform_admin"])
    return await client.put(PATH, headers=reviewer, json=ref | {"note": "复核通过"})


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
    assert (await client.post(PATH + "/simulate", headers=reader, json=body)).status_code == 403
    response = await _publish(client, idp, headers=admin, json=body)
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
    assert (await _publish(client, idp, headers=admin, json=body)).status_code == 409
    body.update(previous=saved["revision"], observed=saved["observed"], policy=start["policy"])
    litellm.router_settings["timeout"] = 599
    assert (await _publish(client, idp, headers=admin, json=body)).status_code == 409
    drift = (await client.get(PATH, headers=admin)).json()
    assert drift["state"] == "drift" and "timeout" in drift["differences"]
    body.update(observed=drift["observed"])
    litellm.fail_next["/config/update"] = 503
    partial = (await _publish(client, idp, headers=admin, json=body)).json()
    assert partial["state"] == "unavailable" and partial["revision"] > saved["revision"]
    assert partial["issues"] and partial["differences"]
    body.update(previous=partial["revision"], observed=partial["observed"])
    reverted = (await _publish(client, idp, headers=admin, json=body)).json()
    assert reverted["state"] == "matched" and not litellm.cache_settings["supported_call_types"]
    restored = (
        await _publish(
            client,
            idp,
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
        {"cache": "s3"},
        {"strategy": "custom"},
        {"extra": {"api_key": "foo"}},
        {"groups": [{"name": "test", "members": ["exp/secret"], "strategy": "least-busy"}]},
        {"fallback": [{"source": "alpha", "kind": "fallbacks", "targets": ["exp/beta"]}]},
    ):
        r = await client.post(PATH + "/simulate", headers=admin, json=body | {"policy": invalid})
        assert r.status_code == 422, r.text
    for path in ("/cache/settings", "/router/settings", "/gw/routing/runtime"):
        litellm.fail_next[path] = 500
        assert (await _publish(client, idp, headers=admin, json=body)).status_code == 503
    litellm.router_settings["enable_pre_call_checks"] = False
    assert (await _publish(client, idp, headers=admin, json=body)).status_code == 503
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
        {
            "strategy": "cost-based-routing",
            "cost_plan": {
                "rules": [{"model": "a", "priority": 5, "targets": ["model-b"], "action": "prefer"}]
            },
        },
        {
            "strategy": "cost-based-routing",
            "cost_plan": {
                "rules": [
                    {
                        "model": "a",
                        "priority": 5,
                        "targets": ["model-a"],
                        "action": "prefer",
                        "remaining_below": 10,
                    }
                ]
            },
        },
        {
            "strategy": "cost-based-routing",
            "cost_plan": {
                "rules": [{"model": "a", "priority": 5, "targets": ["model-a"], "action": "prefer"}]
                * 2
            },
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
        response = await _publish(
            client,
            idp,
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
    litellm.routing_runtime["semantic_opt_ins"] = 0
    await submit_cache("redis-semantic", 409)
    litellm.routing_runtime["semantic_opt_ins"] = 1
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


async def test_immutable_simulation_review_and_concurrent_apply(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    maker = idp.headers("maker", ["platform_admin"])
    checker = idp.headers("checker", ["platform_admin"])
    reader = idp.headers("read", ["auditor"])
    async with sessionmaker.begin() as db:
        org = CustomerOrg(name="不会显示在仿真报告中")
        db.add(org)
        await db.flush()
        for age in (1, 3, 31):
            db.add(
                UsageRecord(
                    settle_key=f"usage:{age}",
                    call_id=f"private-{age}",
                    customer_org_id=org.id,
                    token_id="secret",
                    model="public",
                    channel_id="primary",
                    usage={},
                    usage_source="upstream",
                    succeeded=True,
                    price_tier="standard",
                    bill_micros=0,
                    occurred_at=datetime.now(UTC) - timedelta(days=age),
                )
            )
    channel = await client.post(
        "/api/v1/channels",
        headers=maker,
        json={
            "name": "primary",
            "model": "public",
            "provider": "openai",
            "upstream_model": "secret",
            "compliance_level": "official",
        },
    )
    assert channel.status_code == 201, channel.text
    board = (await client.get(PATH, headers=maker)).json()
    body = {
        "previous": 0,
        "observed": board["observed"],
        "note": "切换",
        "policy": {
            "timeout": 45,
            "groups": [{"name": "group", "members": ["public"], "strategy": "priority"}],
        },
    }
    assert (await client.put(PATH, headers=maker, json=body)).status_code == 422
    report = await client.post(PATH + "/simulate", headers=maker, json=body)
    assert report.status_code == 200, report.text
    assert "secret" not in report.text and "private" not in report.text
    data = report.json()
    assert data["affected_tenants"] == 1 and data["affected_calls"] == 2
    assert data["impact"][0]["after"] == ["primary"] and not data["impact"][0]["before"]
    assert {"field": "timeout", "before": "未接管", "after": "45"} in data["diff"]
    ref = {"simulation_id": data["simulation_id"]}
    approval = ref | {"note": "通过"}
    assert (await client.put(PATH, headers=checker, json=approval)).status_code == 409
    assert (await client.post(PATH + "/submit", headers=checker, json=ref)).status_code == 403
    assert (await client.post(PATH + "/submit", headers=maker, json=ref)).status_code == 200
    assert (await client.post(PATH + "/submit", headers=maker, json=ref)).status_code == 409
    assert (await client.put(PATH, headers=maker, json=approval)).status_code == 403
    assert (await client.put(PATH, headers=reader, json=approval)).status_code == 403
    tamper = approval | {"policy": {"timeout": 5}}
    assert (await client.put(PATH, headers=checker, json=tamper)).status_code == 422
    assert "timeout" not in litellm.router_settings
    attempts = await asyncio.gather(
        *(client.put(PATH, headers=checker, json=approval) for _ in range(2))
    )
    assert sorted(r.status_code for r in attempts) == [200, 409]
    assert litellm.router_settings["timeout"] == 45
    current = (await client.get(PATH, headers=checker)).json()
    assert not current["pending"] and len(current["history"]) == 1
    assert current["history"][0]["applicant"] == "maker"
    assert current["history"][0]["actor"] == "checker"
    assert (await client.get("/api/v1/audit/verify", headers=checker)).json()["ok"]


async def test_stale_proposals_withdrawal_rejection_and_production(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    maker = idp.headers("maker", ["platform_admin"])
    checker = idp.headers("checker", ["platform_admin"])
    board = (await client.get(PATH, headers=maker)).json()
    body = {
        "previous": 0,
        "observed": board["observed"],
        "note": "测试基线",
        "policy": {"retries": 1},
    }
    for reviewer in (maker, checker):
        data = (await client.post(PATH + "/simulate", headers=maker, json=body)).json()
        ref = {"simulation_id": data["simulation_id"]}
        assert (await client.post(PATH + "/submit", headers=maker, json=ref)).status_code == 200
        litellm.router_settings["timeout"] = 60
        approval = ref | {"note": "复核"}
        assert (await client.put(PATH, headers=checker, json=approval)).status_code == 409
        litellm.router_settings.pop("timeout")
        rejected = await client.post(PATH + "/reject", headers=reviewer, json=approval)
        assert not rejected.json()["pending"]
        assert (await client.put(PATH, headers=checker, json=approval)).status_code == 409
    data = (await client.post(PATH + "/simulate", headers=maker, json=body)).json()
    ref = {"simulation_id": data["simulation_id"]}
    assert (await client.post(PATH + "/submit", headers=maker, json=ref)).status_code == 200
    channel = await client.post(
        "/api/v1/channels",
        headers=maker,
        json={
            "name": "test",
            "model": "public",
            "upstream_model": "name",
            "provider": "openai",
            "compliance_level": "official",
        },
    )
    assert channel.status_code == 201, channel.text
    assert (await client.put(PATH, headers=checker, json=ref | {"note": "复核"})).status_code == 409
    assert "num_retries" not in litellm.router_settings
    assert isinstance(client._transport, httpx.ASGITransport)
    assert isinstance(client._transport.app, FastAPI)
    monkeypatch.setattr(client._transport.app.state.settings, "env", "prod")
    board = (await client.get(PATH, headers=maker)).json()
    assert board["production"]
    body["observed"] = board["observed"]
    for policy in (
        {"strategy": "usage-based-routing"},
        {"strategy": "usage-based-routing-v2"},
        {
            "groups": [
                {"name": "group", "members": ["public"], "strategy": "usage-based-routing-v2"}
            ]
        },
    ):
        denied = await client.post(
            PATH + "/simulate", headers=maker, json=body | {"policy": policy}
        )
        assert denied.status_code == 422 and "生产环境" in denied.text


async def test_no_overwrite_after_preflight_drift(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    maker = idp.headers("maker", ["platform_admin"])
    board = (await client.get(PATH, headers=maker)).json()
    body = {
        "previous": 0,
        "observed": board["observed"],
        "note": "缓存连通性测试期间发生外部变更",
        "policy": {"cache": "redis"},
    }

    async def changed() -> None:
        litellm.router_settings["timeout"] = 599

    litellm.during["/cache/settings/test"] = changed
    response = await _publish(client, idp, maker, body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["state"] == "unavailable" and "未下发" in result["issues"][0]
    assert litellm.router_settings["timeout"] == 599 and not litellm.cache_settings


async def test_channel_health_cooldown_and_fallback_candidates(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor = idp.headers("maker", ["platform_admin"])
    for model in ("chat", "backup", "spare"):
        res = await client.post(
            "/api/v1/channels",
            headers=actor,
            json={
                "name": "ch-" + model,
                "model": model,
                "upstream_model": "hidden",
                "provider": "openai",
                "compliance_level": "official",
            },
        )
        assert res.status_code == 201
    original = litellm._dispatch

    def dispatch(req: httpx.Request, path: str) -> httpx.Response:
        if path == "/health/latest":
            return httpx.Response(
                200,
                json={
                    "latest_health_checks": {
                        "ch-backup": {
                            "model_id": "ch-backup",
                            "status": "unhealthy",
                            "error_message": "hidden",
                            "checked_at": "2026-12-19T02:00:00Z",
                        }
                    }
                },
            )
        return original(req, path)

    monkeypatch.setattr(litellm, "_dispatch", dispatch)
    litellm.routing_runtime.update(cooldowns=["ch-backup"], billing_circuit_open=True)
    board = await client.get(PATH, headers=actor)
    assert "hidden" not in board.text
    state = board.json()
    assert state["billing_circuit_open"] and state["queued"] == 0
    assert state["deployments"][0]["health"] == "unhealthy"
    body = {
        "previous": 0,
        "observed": state["observed"],
        "note": "测试备用链",
        "policy": {
            "fallback": [
                {"source": "chat", "targets": ["backup"], "kind": "fallbacks"},
                {"source": "backup", "targets": ["spare"], "kind": "fallbacks"},
            ]
        },
    }
    report = (await client.post(PATH + "/simulate", headers=actor, json=body)).json()
    impact = {r["model"]: r for r in report["impact"]}
    assert impact["backup"]["after"] == []
    assert impact["chat"]["proposed_fallbacks"] == {"fallbacks": ["ch-spare"]}
    litellm.routing_runtime.update(cooldowns=[])
    ref = {"simulation_id": report["simulation_id"]}
    assert (await client.post(PATH + "/submit", headers=actor, json=ref)).status_code == 409


async def test_offline_protocol_preflight_and_scoped_metrics(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    reader = idp.headers("reader", ["auditor"])
    path = PATH + "/preflight"
    sample = {
        "prompt": "private-synthetic",
        "temperature": 0.5,
        "system": "use Chinese",
        "stop": "END",
        "output": 32,
        "protocol": "anthropic",
        "stream": True,
        "mode": "tool",
    }
    rejected = await client.post(path, headers=idp.customer_headers("a"), json=sample)
    assert rejected.status_code == 403
    response = await client.post(path, headers=reader, json=sample)
    assert response.status_code == 200 and "private-synthetic" not in response.text
    assert {"system", "stop_sequences", "tools", "tool_choice"} <= set(response.json()["fields"])
    invalid = await client.post(path, headers=reader, json=sample | {"temperature": 1.5})
    assert invalid.status_code == 400 and "temperature" in invalid.text
    valid = await client.post(
        path,
        headers=reader,
        json=sample | {"temperature": 1.5, "protocol": "openai", "mode": "schema"},
    )
    assert {"response_format", "stop"} <= set(valid.json()["fields"])
    start = (await client.get(PATH, headers=reader)).json()
    policy = start["policy"]
    body = {"previous": 0, "observed": start["observed"], "note": "演练熔断", "policy": policy}
    policy["admission"].update(
        default_output=512, breaker_percent=55, max_attempts=5, first_token_ms=2000, connect_ms=3000
    )
    invalid = await client.post(PATH + "/simulate", headers=admin, json=body)
    assert invalid.status_code == 422 and "首包时限" in invalid.text
    policy["admission"]["connect_ms"] = 1000
    litellm.routing_runtime.update(
        circuits={"hidden-experiment": {"owner": "secret"}},
        waiting=4,
        traffic=[
            {
                "path": "/v1/messages",
                "requests": 2,
                "streamed": 1,
                "interrupted": 1,
                "failed": 1,
                "retries": 0,
                "fallbacks": 0,
                "first_samples": 1,
                "overhead_p99_ms": 12,
                "mean_ms": 24,
                "latest_error": "stream_interrupted",
            }
        ],
    )
    response = await _publish(client, idp, admin, body)
    assert response.status_code == 200 and response.json()["state"] == "matched"
    assert response.json()["traffic"][0]["overhead_p99_ms"] == 12
    assert response.json()["waiting"] == 4
    assert "hidden-experiment" not in response.text
    check = await client.post(path, headers=reader, json=sample | {"output": 0})
    assert check.json()["output"] == 512
