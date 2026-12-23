import httpx
from portal_fakes import FakeIdP


async def test_config_roles_audit_conflict_and_ranges(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    path = "/api/v1/integrations"
    admin = idp.headers("admin", ["platform_admin"])
    audit = idp.headers("reader", ["auditor"])
    for denied in (idp.customer_headers("admin"), idp.headers("none")):
        assert (await client.get(path, headers=denied)).status_code == 403
    r = await client.get(path, headers=audit)
    assert r.status_code == 200
    assert not any(marker in r.text for marker in ("http://", "postgresql:", "secret", "password"))
    policy = r.json()["health"]
    change = {"previous": policy, "policy": policy | {"window_minutes": 22}, "note": "日常调整"}
    url = path + "/channel-health"
    assert (await client.put(url, headers=audit, json=change)).status_code == 403
    for invalid in (
        {"error_percent": 101},
        {"window_minutes": 0},
        {"min_calls": -1},
        {"enabled": True},
    ):
        response = await client.put(url, headers=admin, json=change | {"policy": policy | invalid})
        assert response.status_code == 422
    assert (await client.put(url, headers=admin, json=change)).status_code == 200
    assert (await client.get(path, headers=audit)).json()["health"] == change["policy"]
    assert (await client.put(url, headers=admin, json=change)).status_code == 409
    history = (
        await client.get(
            "/api/v1/audit/events", params={"action": "platform_setting.set"}, headers=audit
        )
    ).json()
    assert [row["note"] for row in history["items"]] == ["日常调整"]
