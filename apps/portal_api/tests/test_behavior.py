import httpx
from portal_fakes import FakeIdP


async def test_threshold_deny_mfa_and_cas(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    ops = idp.headers("ops", ["operations"])
    url = "/api/v1/moderation/behavior"
    body = {"revision": 0, "controls": {"signup": 1}, "reason": "窗口校验"}
    assert (await client.put(url, headers=ops, json=body)).status_code == 204
    assert (await client.put(url, headers=ops, json=body)).status_code == 409

    async def signup(name: str) -> int:
        return (
            await client.post(
                "/api/v1/customer-orgs",
                headers=idp.customer_headers(name),
                json={"org_name": name, "display_name": name},
            )
        ).status_code

    assert await signup("first") == 201
    assert await signup("second") == 429
    state = (await client.get(url, headers=ops)).json()
    assert state["signals"][0]["decision"] == "超过频率"
    key = state["signals"][0]["code"]
    assert (
        await client.put(
            url,
            headers=ops,
            json={**body, "revision": state["revision"], "controls": {"denied": [key]}},
        )
    ).status_code == 204
    assert await signup("third") == 403
    state = (await client.get(url, headers=ops)).json()
    assert (
        await client.put(
            url,
            headers=ops,
            json={**body, "revision": state["revision"], "controls": {"require_mfa": ["signup"]}},
        )
    ).status_code == 204
    assert await signup("fourth") == 403
    assert (await client.get(url, headers=idp.customer_headers("first"))).status_code == 403
