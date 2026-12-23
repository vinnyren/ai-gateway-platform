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


async def test_one_time_check_bound_to_principal_and_action(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    ops = idp.headers("ops", ["operations"])
    headers = idp.customer_headers("owner")
    route = "/api/v1/human-check/signup"
    assert (await client.post(route, headers=ops)).status_code == 403
    assert not (await client.post(route, headers=headers)).json()["nonce"]
    assert (
        await client.put(
            "/api/v1/moderation/behavior",
            headers=ops,
            json={
                "revision": 0,
                "controls": {"human_check": ["signup", "payment"]},
                "reason": "启用一次性核验",
            },
        )
    ).status_code == 204

    async def solve(action: str = "signup") -> dict[str, str]:
        q = (await client.post("/api/v1/human-check/" + action, headers=headers)).json()
        return {
            "X-Human-Check": q["nonce"],
            "X-Human-Answer": str(sum(map(int, q["prompt"].split("+")))),
        }

    async def signup(name: str, proof: dict[str, str]) -> int:
        return (
            await client.post(
                "/api/v1/customer-orgs",
                headers={**idp.customer_headers(name), **proof},
                json={"org_name": name, "display_name": name},
            )
        ).status_code

    assert await signup("owner", {}) == 403
    assert await signup("owner", await solve("payment")) == 403
    wrong = await solve()
    assert await signup("owner", {**wrong, "X-Human-Answer": "0"}) == 403
    assert await signup("owner", wrong) == 403
    stale = await solve()
    valid = await solve()
    assert await signup("owner", stale) == 403
    assert await signup("other", valid) == 403
    assert await signup("owner", valid) == 201
    assert await signup("owner", valid) == 403
