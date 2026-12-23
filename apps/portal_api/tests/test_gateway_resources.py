"""门户授权、网关回读及租户隔离。真实代理的契约另测。"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from portal_fakes import FakeIdP, FakeLiteLLM
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_channels import _book, _kek, _official, _publish

from portal_api.api.lens_insight_routes import patterns
from portal_api.gateway_resources import ResourceSpec, payload
from portal_api.main import create_app
from portal_api.settings import Settings

ROOT = "/api/v1/gateway"


def test_no_arbitrary_targets_and_only_explicit_tools() -> None:
    allowed = {
        "mcp.search": "https://upstream.invalid/mcp",
        "pass.direct": "https://upstream.invalid",
    }
    for target, tools in [
        ("https://upstream.invalid", ["search"]),
        ("mcp.search", ["*"]),
        ("pass.direct", ["search"]),
    ]:
        with pytest.raises(HTTPException):
            payload(ResourceSpec(name="test", family="mcp", target=target, tools=tools), allowed)
    m = payload(
        ResourceSpec(name="test", family="mcp", target="mcp.search", tools=["search"]), allowed
    )
    assert m["allow_all_keys"] is False and m["allowed_tools"] == ["search"]
    p = payload(ResourceSpec(name="test", family="pass", target="pass.direct"), allowed)
    assert p["auth"] is True and p["include_subpath"] is False and p["methods"] == ["POST"]


def test_workflow_requires_repetition_and_safe_tool_names() -> None:
    r = {"trace": "a", "steps": ["run", "verify"], "amount": 5, "missing": 0}
    assert not patterns([r])
    assert not patterns([r | {"steps": ["\n", "verify"]}] * 2)
    found = patterns([r, r | {"trace": "b", "missing": 1}])
    assert (found[0].cost, found[0].incomplete, found[0].evidence) == (10, 1, ["a", "b"])


async def test_guard_permissions_drift_and_no_leaks(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    path = ROOT + "/resources"
    data = {"spec": {"family": "guard", "name": "budget", "terms": ["blocked"]}, "note": "创建"}
    for h in [idp.customer_headers("admin"), idp.headers("emp")]:
        assert (await client.get(path, headers=h)).status_code == 403
    assert (
        await client.put(path, json=data, headers=idp.headers("a", ["auditor"]))
    ).status_code == 403

    async def write(body: dict[str, Any], code: int = 200) -> None:
        response = await client.put(path, json=body, headers=admin)
        assert response.status_code == code
        if code == 200:
            assert response.json()["state"] == "published"

    await write(data)
    await write(data, 409)
    history = path + "/history/guard/budget"
    assert (await client.get(history, headers=idp.customer_headers("admin"))).status_code == 403
    versions = (await client.get(history, headers=admin)).json()
    assert len(versions) == 1 and versions[0]["spec"]["terms"] == ["blocked"]
    docs = litellm.resources.docs["/guardrails"]
    docs[-1]["litellm_params"]["api_key"] = "do-not-output"
    res = await client.get(path, headers=admin)
    assert "do-not-output" not in res.text
    item = next(i for i in res.json()["objects"] if i["managed"])
    assert item["drift"] and item["name"] == "gw_budget"
    trial = {"name": "gw_budget", "sample": "blocked"}
    assert (await client.post(ROOT + "/guard-test", json=trial, headers=admin)).status_code == 409
    await write(data | {"revision": item["revision"]})
    assert (await client.post(ROOT + "/guard-test", json=trial, headers=admin)).json() == {
        "verdict": "已拦截"
    }


async def test_service_account_project_only_and_policy(
    sessionmaker: async_sessionmaker[AsyncSession], idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    app = create_app(
        Settings(channel_kek=SecretStr(_kek())),
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
    )
    staff = {
        k: idp.headers(k, [v])
        for k, v in {"admin": "platform_admin", "ops": "operations", "fin": "finance"}.items()
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://portal", headers=staff["admin"]
    ) as c:
        await _publish(c, staff, _book(None))
        dept = (await c.post("/api/v1/departments", json={"name": "项目组"})).json()
        p = (
            await c.post(f"/api/v1/departments/{dept['id']}/projects", json={"name": "开发"})
        ).json()
        ch = await c.post("/api/v1/channels", json=_official())
        assert ch.status_code == 201, ch.text
        request = {
            "project_id": p["id"],
            "alias": "web-service",
            "models": ["deepseek-chat"],
            "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        }
        path = ROOT + "/keys/service"
        route = "/api/v1/routing"
        board = (await c.get(route)).json()
        settings = {"style": "slug", "prefix": "web-", "rpm": 10, "pseudonym": True}
        candidate = {
            "previous": 0,
            "note": "签发规则",
            "observed": board["observed"],
            "policy": board["policy"] | {"key_rules": settings},
        }
        invalid = candidate | {"policy": {"key_rules": {"style": "slug", "prefix": "A"}}}
        assert (await c.post(route + "/simulate", json=invalid)).status_code == 422
        preview = await c.post(route + "/simulate", json=candidate)
        assert preview.status_code == 200, preview.text
        change = {"simulation_id": preview.json()["simulation_id"]}
        assert (await c.post(route + "/submit", json=change)).status_code == 200
        approval = await c.put(
            route,
            headers=idp.headers("second", ["platform_admin"]),
            json=change | {"note": "复核签发"},
        )
        assert approval.status_code == 200, approval.text
        assert (await c.post(path, json=request | {"alias": "app-worker"})).status_code == 422
        assert (await c.post(path, json=request | {"models": ["hidden"]})).status_code == 422
        result = await c.post(path, json=request)
        assert result.status_code == 201, result.text
        assert not result.json()["employee_id"] and result.headers["cache-control"] == "no-store"
        assert (await c.post(path, json=request)).status_code == 409
        key = ROOT + "/keys/" + result.json()["id"]
        first = await c.get(key)
        assert result.json()["key"] not in first.text
        assert first.json()["values"]["rpm"] == 10
        assert (
            await c.put(
                key,
                json={"revision": first.json()["revision"], "values": {"rpm": 11}, "note": "超限"},
            )
        ).status_code == 422
        update = {
            "revision": first.json()["revision"],
            "values": {"aliases": {"chat": "hidden"}},
            "note": "审批",
        }
        assert (await c.put(key, json=update)).status_code == 422
        update["values"] = {
            "aliases": {"chat": "deepseek-chat"},
            "blocked": True,
            "daily": 2,
            "rpm": 5,
            "tags": ["finance"],
            "access": {"denied_cidrs": ["192.0.2.1"], "endpoints": ["chat"]},
            "temp": 1,
            "hours": 4,
        }
        actual = await c.put(key, json=update)
        assert actual.status_code == 200, actual.text
        assert actual.json()["values"]["blocked"] and actual.json()["temp_amount"] == 1
        assert actual.json()["ceiling"] == 3
        assert len((await c.get(ROOT + "/keys?q=finance")).json()["tokens"]) == 1
        from portal_api.api.key_policy_routes import reconcile_grants

        later = datetime.now(UTC) + timedelta(hours=5)
        litellm.fail_next["/key/update"] = 500
        assert await reconcile_grants(sessionmaker, litellm.admin(), later) == 1
        assert await reconcile_grants(sessionmaker, litellm.admin(), later) == 0
        assert await reconcile_grants(sessionmaker, litellm.admin(), later) == 0
        restored = (await c.get(key)).json()
        assert restored["ceiling"] == 2 and not restored["temp_until"]
        assert restored["values"]["tags"] == ["finance"]
        assert restored["values"]["access"]["denied_cidrs"] == ["192.0.2.1/32"]
        assert (await c.put(key, json=update)).status_code == 409
        assert (await c.get(key, headers=idp.customer_headers("admin"))).status_code == 403


async def test_cannot_attach_or_retire_dependencies(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    path = ROOT + "/resources"

    async def apply(spec: dict[str, Any], code: int = 200, revision: str = "") -> None:
        response = await client.put(
            path,
            headers=admin,
            json={"spec": spec, "note": "策略组引用", "revision": revision},
            params={"retire": bool(revision)},
        )
        assert response.status_code == code, response.text
        if code == 200:
            assert response.json()["state"] == "published"

    policy = {"family": "policy", "name": "team_policy", "guards": ["system_safety"]}
    await apply(policy, 422)
    guard = {"family": "guard", "name": "for_team", "terms": ["term"]}
    await apply(guard)
    await apply(policy | {"guards": ["gw_for_team"]})
    rows = (await client.get(path, headers=admin)).json()["objects"]
    version = next(item["revision"] for item in rows if item["name"] == "gw_for_team")
    await apply(guard, 409, version)


def test_judge_uses_percentage_criterion_weights() -> None:
    spec = ResourceSpec(
        family="guard",
        name="judge",
        provider="llm_as_a_judge",
        description="核对",
        judge="approved",
        threshold=0.82,
    )
    settings = payload(spec, {})["guardrail"]["litellm_params"]
    assert (
        settings["overall_threshold"] == 82
        and sum(row["weight"] for row in settings["criteria"]) == 100
    )
