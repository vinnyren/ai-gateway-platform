from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.audit import verify_chain
from portal_api.models import AuditLog

BASE = "/api/v1/downstream"


async def test_staff_scope_and_unsafe_inputs(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    reader = idp.headers("ops", ["operations"])
    customer = idp.customer_headers("admin", realm_access={"roles": ["platform_admin"]})
    body = dict(kind="organization", action="create", id="acme", alias="acme", note="接入")
    for denied in (customer, idp.headers("none"), idp.headers("billing", ["finance"])):
        assert (await client.get(BASE, headers=denied)).status_code == 403
        assert (await client.post(BASE + "/entities", headers=denied, json=body)).status_code == 403
    assert (await client.get(BASE + "/connection", headers=reader)).status_code == 403
    assert (await client.post(BASE + "/entities", headers=reader, json=body)).status_code == 403
    assert (await client.get(BASE, headers=reader)).status_code == 200
    for patch in (
        {"id": "../keys"},
        {"id": "a%2fb"},
        {"id": "."},
        {"id": "a,b"},
        {"alias": "bad\nheader"},
        {"budget": {"max_budget": -1}},
        {"budget": {"budget_duration": "0d"}},
        {"note": "  "},
        {"team_id": "internal"},
        {"parent_org_id": "x"},
        {"blocked": True},
        {"kind": "member"},
    ):
        assert (
            await client.post(BASE + "/entities", headers=admin, json=body | patch)
        ).status_code == 422
    assert not litellm.downstream.orgs
    litellm.fail_next["/management/v1/customer_organizations"] = 500
    failed = await client.post(BASE + "/entities", headers=admin, json=body)
    assert failed.status_code == 502 and "injected" not in failed.text
    assert (await client.post(BASE + "/entities", headers=admin, json=body)).status_code == 204
    assert (await client.post(BASE + "/entities", headers=admin, json=body)).status_code == 409
    usage = {
        "kind": "organization",
        "entity_id": "acme",
        "start": "2026-12-01",
        "end": "2026-12-08",
    }
    result = await client.get(BASE + "/usage", headers=reader, params=usage)
    assert result.json()[0]["metrics"]["total_tokens"] == 800
    assert "sk-" not in result.text and "api_keys" not in result.text
    for patch in ({"entity_id": "a,b"}, {"start": "2026-12-10"}, {"start": "2026-01-01"}):
        assert (
            await client.get(BASE + "/usage", headers=reader, params=usage | patch)
        ).status_code == 422


async def test_hierarchy_templates_legacy_audit(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    admin = idp.headers("a", ["platform_admin"])
    cases: list[tuple[str, dict[str, Any]]] = [
        ("organization", {}),
        ("team", {"parent_org_id": "organization-1"}),
        ("member", {"parent_org_id": "organization-1", "parent_team_ids": ["team-1"]}),
        ("legacy", {}),
    ]
    for kind, kwargs in cases:
        body = dict(
            action="create",
            kind=kind,
            id=kind + "-1",
            alias=kind,
            budget={"max_budget": 100},
            note="接入",
        )
        r = await client.post(BASE + "/entities", json=body | kwargs, headers=admin)
        assert r.status_code == 204, r.text
    assert not litellm.teams and not litellm.keys
    for index in range(108):
        litellm.downstream.members[str(index)] = {"customer_member_id": str(index)}
    data = (await client.get(BASE, headers=admin)).json()
    assert len(data["members"]) == 109
    assert data["members"][0]["parent_team_ids"] == ["team-1"]
    assert (await client.get(BASE + "/legacy", headers=admin)).json()[0]["budget"][
        "max_budget"
    ] == 100
    templates = dict(
        expected_revision=data["organizations"][0]["templates"]["budget_groups_revision"],
        org_id="organization-1",
        default_budgets=[{"name": "套餐", "max_budget": 20}],
        default_budget_template="套餐",
        note="成员模板",
    )
    assert (await client.put(BASE + "/templates", json=templates, headers=admin)).status_code == 204
    assert (await client.put(BASE + "/templates", json=templates, headers=admin)).status_code == 409
    mutation = dict(
        action="update",
        kind="member",
        id="member-1",
        note="额度调整",
        budget_override={"max_budget": 130},
    )
    assert (await client.post(BASE + "/entities", json=mutation, headers=admin)).status_code == 422
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    mutation["budget_override_expires_at"] = future
    assert (await client.post(BASE + "/entities", json=mutation, headers=admin)).status_code == 204
    removal = dict(action="delete", kind="team", id="team-1", note="关联检查")
    result = await client.post(BASE + "/entities", json=removal, headers=admin)
    assert result.status_code == 409 and "sk-" not in result.text
    for kind in ["member", "team", "organization", "legacy"]:
        result = await client.post(
            BASE + "/entities", json=removal | {"kind": kind, "id": kind + "-1"}, headers=admin
        )
        assert result.status_code == 204
    async with sessionmaker() as session:
        assert (await verify_chain(session)).ok
        rows = list(
            await session.scalars(select(AuditLog).where(AuditLog.resource_type == "downstream"))
        )
        assert any(r.action.endswith(".unconfirmed") for r in rows)
        assert any(r.action == "downstream.templates.applied" for r in rows)
        assert all(r.actor == "a" and r.note for r in rows)


async def test_charge_scoped_and_redacted(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    admin = idp.headers("operator", ["platform_admin"])
    body = dict(entity_id="starlink", kind="member", call_id="demo-starlink")
    path = BASE + "/charges"
    r = await client.post(path, json=body, headers=admin)
    assert (
        r.status_code == 200
        and "redact-me" not in r.text
        and r.headers["cache-control"] == "no-store"
    )
    assert r.json() == [
        dict(model="aurora-chat", duration_ms=328, status="success", spend=0.0032, tokens=800)
    ]
    for diff in [dict(entity_id="elsewhere"), dict(kind="legacy")]:
        assert (await client.post(path, json=body | diff, headers=admin)).json() == []
    assert (
        await client.post(path, json=body, headers=idp.customer_headers("operator"))
    ).status_code == 403
