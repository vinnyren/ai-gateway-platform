import httpx
import pytest
from portal_fakes import FakeIdP
from test_api import _setup_dept


async def test_directory_delta(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    dep, _, _ = await _setup_dept(client, idp)
    url = "/api/v1/employees/directory/sync"
    admin = idp.headers("admin", ["platform_admin"])
    event = {
        "source": "SCIM",
        "externalId": "bob",
        "displayName": "Bob",
        "active": False,
        "version": 1,
        "department_id": dep,
    }
    assert (await client.post(url, headers=idp.headers("alice"), json=event)).status_code == 403
    assert (
        await client.post(url, headers=admin, json={**event, "externalId": "admin"})
    ).status_code == 409
    plan = await client.post(url, headers=admin, json=event)
    assert plan.json()["removed_roles"] == 1
    apply = {**event, "expected": plan.json()["stamp"]}
    assert (
        await client.post(url, headers=admin, json={**apply, "active": True})
    ).status_code == 409
    assert (await client.post(url, headers=admin, json=apply)).status_code == 200
    assert (await client.post(url, headers=admin, json=apply)).status_code == 409
    assert (
        await client.post(url, headers=admin, json={**event, "version": 2, "active": True})
    ).status_code == 409
    assert (
        await client.post(url, headers=admin, json={**event, "version": 2, "source": "LDAP"})
    ).status_code == 409
    result = await client.get("/api/v1/employees?q=bob&status=disabled", headers=admin)
    assert result.json()["items"][0]["directory_version"] == 1


async def test_ancestor_abac_cannot_be_relaxed_by_descendant(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    dep, _, _ = await _setup_dept(client, idp)
    root = "/api/v1/departments"
    admin = idp.headers("admin", ["platform_admin"])
    parent = (await client.post(root, headers=admin, json={"name": "集团"})).json()["id"]
    assert (
        await client.patch(f"{root}/{dep}", headers=admin, json={"parent_id": parent})
    ).status_code == 200
    policy = {"previous": {}, "reason": "仅开放内网", "policy": {"sources": ["192.0.2.0/24"]}}
    assert (
        await client.put(f"{root}/{parent}/issue-policy", headers=admin, json=policy)
    ).status_code == 200
    sim = await client.post(
        f"{root}/{dep}/issue-policy/simulate", headers=admin, json={"policy": {}}
    )
    assert "上级部门" in sim.json()[0]
    issue = f"{root}/{dep}/tokens"
    h = idp.headers("alice")
    assert (await client.post(issue, headers=h, json={"alias": "test"})).status_code == 403
    key = await client.post(
        issue, headers=h, json={"alias": "valid", "allowed_cidrs": ["192.0.2.16"]}
    )
    assert key.status_code == 201


def test_scim_requires_bound_subject_timestamp_and_explicit_status() -> None:
    from portal_api.api.org_routes import parse_scim

    user = {
        "id": "scim-1",
        "externalId": "oidc-user",
        "active": False,
        "displayName": "安宁",
        "meta": {"lastModified": "2026-12-19T10:20:33Z"},
    }
    row = parse_scim(user, "scim-1")
    assert row.subject == "oidc-user" and row.version and not row.active
    for invalid in [
        {"id": "other"},
        {"active": None},
        {"active": "false"},
        {"meta": {"lastModified": "2026-01-01"}},
    ]:
        with pytest.raises(ValueError):
            assert isinstance(invalid, dict)
            parse_scim({**user, **invalid}, "scim-1")


async def test_directory_lookup_bound_to_change(
    client: httpx.AsyncClient, idp: FakeIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    from portal_api.api import org_routes

    dep, _, _ = await _setup_dept(client, idp)
    admin = idp.headers("admin", ["platform_admin"])
    record = org_routes.DirectoryRecord(subject="eve", display_name="王青", active=True, version=5)
    history = []

    async def read(source: str, subject: str, *_: object) -> org_routes.DirectoryRecord:
        history.append((source, subject))
        return record

    monkeypatch.setattr(org_routes, "_read_directory", read)
    url = "/api/v1/employees/directory/sync"
    event = {
        "directory_id": "scim-1",
        "source": "SCIM",
        "externalId": "eve",
        "displayName": "王青",
        "active": True,
        "version": 5,
        "department_id": dep,
    }
    preview = await client.post(url, headers=admin, json=event)
    assert preview.status_code == 200
    record.active = False
    result = await client.post(
        url, headers=admin, json={**event, "expected": preview.json()["stamp"]}
    )
    assert result.status_code == 409
    assert history == [("SCIM", "scim-1")] * 2
    assert not (await client.get("/api/v1/employees?q=eve", headers=admin)).json()["items"]
    bad = {**event, "directory_id": "../other"}
    assert (await client.post(url, headers=admin, json=bad)).status_code == 422
