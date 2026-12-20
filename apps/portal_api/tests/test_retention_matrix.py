import httpx
from portal_fakes import FakeIdP


async def test_matrix_review_permissions_stale_and_evidence(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    path = "/api/v1/governance/retention"
    url = path + "/matrix"
    admin = idp.headers("admin", ["platform_admin"])
    finance = idp.headers("fin", ["finance"])
    assert (await client.get(url, headers=idp.headers("user"))).status_code == 403
    state = (await client.get(url, headers=admin)).json()
    assert len(state["rows"]) == 6
    periods = state["active"]
    change = {
        "revision": state["revision"],
        "decision": "propose",
        "periods": periods,
        "note": "延长期限",
    }
    periods["usage"] -= 1
    assert (await client.post(url, headers=admin, json=change)).status_code == 409
    periods["usage"] += 8
    assert (await client.post(url, headers=admin, json=change)).status_code == 204
    assert (await client.post(url, headers=admin, json=change)).status_code == 409
    state = (await client.get(url, headers=finance)).json()
    assert state["pending"] == periods and state["pending"] != state["active"]
    decision = {"revision": state["revision"], "decision": "approve", "note": "复核"}
    assert (await client.post(url, headers=admin, json=decision)).status_code == 403
    assert (await client.post(url, headers=finance, json=decision)).status_code == 204
    assert (await client.get(url, headers=admin)).json()["active"] == periods
    for label in ["regulator", "mlps", "iso"]:
        csv = await client.get(path + "/evidence.csv?template=" + label, headers=finance)
        assert csv.status_code == 200 and "审计日志" in csv.text and "延长期限" not in csv.text
