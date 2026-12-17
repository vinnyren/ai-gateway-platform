"""门户 API 端到端：OIDC 令牌 → 权限 → 数据库 → LiteLLM 投影 → 审计。"""

import httpx
from portal_fakes import FakeIdP, FakeLiteLLM

ADMIN = "admin-sub"


async def _setup_dept(client: httpx.AsyncClient, idp: FakeIdP) -> tuple[str, str, str]:
    """建部门 + 员工 alice（普通成员）+ bob（部门管理员）。"""
    h = idp.headers(ADMIN, ["platform_admin"])
    dept = (await client.post("/api/v1/departments", json={"name": "研发部"}, headers=h)).json()
    alice = await client.post(
        f"/api/v1/departments/{dept['id']}/employees",
        json={"idp_subject": "alice", "display_name": "Alice"},
        headers=h,
    )
    bob = await client.post(
        f"/api/v1/departments/{dept['id']}/employees",
        json={"idp_subject": "bob", "display_name": "Bob"},
        headers=h,
    )
    r = await client.post(
        f"/api/v1/departments/{dept['id']}/role-bindings",
        json={"employee_id": bob.json()["id"], "role": "dept_admin"},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return dept["id"], alice.json()["id"], bob.json()["id"]


async def test_requires_valid_token(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    assert (await client.get("/api/v1/me")).status_code == 401
    expired = idp.headers("x", exp=1)
    assert (await client.get("/api/v1/me", headers=expired)).status_code == 401
    wrong_aud = idp.headers("x", aud="other")
    assert (await client.get("/api/v1/me", headers=wrong_aud)).status_code == 401
    forged = FakeIdP().headers("x")
    assert (await client.get("/api/v1/me", headers=forged)).status_code == 401
    me = await client.get("/api/v1/me", headers=idp.headers("x", ["auditor", "ignored"]))
    body = me.json()
    assert {k: body[k] for k in ("subject", "realm", "platform_roles", "employee", "member")} == {
        "subject": "x",
        "realm": "staff",
        "platform_roles": ["auditor"],
        "employee": None,
        "member": None,
    }
    assert "audit:read" in body["permissions"] and not body["account_disabled"]
    # 不受信的 issuer（即便签名密钥相同）一律拒绝
    other_realm = idp.headers("x", iss="http://idp.test/realms/other")
    assert (await client.get("/api/v1/me", headers=other_realm)).status_code == 401


async def test_department_projected_to_team(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    h = idp.headers(ADMIN, ["platform_admin"])
    r = await client.post("/api/v1/departments", json={"name": "研发部"}, headers=h)
    assert r.status_code == 201
    dept = r.json()
    assert dept["litellm_team_id"] == f"dept-{dept['id']}"
    assert litellm.teams[dept["litellm_team_id"]]["team_alias"] == "研发部"
    dup = await client.post("/api/v1/departments", json={"name": "研发部"}, headers=h)
    assert dup.status_code == 409


async def test_department_rolled_back_when_projection_fails(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    h = idp.headers(ADMIN, ["platform_admin"])
    litellm.fail_next["/team/new"] = 500
    r = await client.post("/api/v1/departments", json={"name": "市场部"}, headers=h)
    assert r.status_code == 502
    assert (await client.get("/api/v1/departments", headers=h)).json() == []
    verify = (await client.get("/api/v1/audit/verify", headers=h)).json()
    assert verify["checked"] == 0


async def test_only_platform_admin_creates_departments(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    for roles in ([], ["auditor"]):
        r = await client.post(
            "/api/v1/departments", json={"name": "x"}, headers=idp.headers("u", roles)
        )
        assert r.status_code == 403


async def test_member_issues_and_revokes_own_token(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, alice, _ = await _setup_dept(client, idp)
    ha = idp.headers("alice")
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens",
        json={"alias": "notebook", "models": ["gpt-x"]},
        headers=ha,
    )
    assert r.status_code == 201, r.text
    token = r.json()
    assert token["key"].startswith("sk-") and token["status"] == "active"
    assert token["employee_id"] == alice
    (stored,) = litellm.keys.values()
    assert stored["key_alias"] == token["id"]
    assert stored["team_id"] == f"dept-{dept}"
    assert stored["metadata"]["employee_id"] == alice

    listed = (await client.get(f"/api/v1/departments/{dept}/tokens", headers=ha)).json()
    assert [t["id"] for t in listed] == [token["id"]]
    assert "key" not in listed[0]

    r = await client.post(f"/api/v1/tokens/{token['id']}/revoke", headers=ha)
    assert r.json()["status"] == "revoked"
    assert litellm.keys == {}
    again = await client.post(f"/api/v1/tokens/{token['id']}/revoke", headers=ha)
    assert again.status_code == 200


async def test_member_cannot_act_for_others(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    dept, _, bob = await _setup_dept(client, idp)
    ha = idp.headers("alice")
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens", json={"alias": "x", "employee_id": bob}, headers=ha
    )
    assert r.status_code == 403
    hb = idp.headers("bob")
    bobs = await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "b"}, headers=hb)
    assert (
        await client.post(f"/api/v1/tokens/{bobs.json()['id']}/revoke", headers=ha)
    ).status_code == 403
    assert (
        await client.post(
            f"/api/v1/departments/{dept}/employees",
            json={"idp_subject": "eve", "display_name": "Eve"},
            headers=ha,
        )
    ).status_code == 403


async def test_dept_admin_scope_is_own_department(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    dept, alice, _ = await _setup_dept(client, idp)
    hb = idp.headers("bob")
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens",
        json={"alias": "for-alice", "employee_id": alice},
        headers=hb,
    )
    assert r.status_code == 201
    other = (
        await client.post(
            "/api/v1/departments",
            json={"name": "财务部"},
            headers=idp.headers(ADMIN, ["platform_admin"]),
        )
    ).json()
    r = await client.post(
        f"/api/v1/departments/{other['id']}/employees",
        json={"idp_subject": "carol", "display_name": "Carol"},
        headers=hb,
    )
    assert r.status_code == 403
    visible = (await client.get("/api/v1/departments", headers=hb)).json()
    assert [d["id"] for d in visible] == [dept]


async def test_issue_failure_marks_token_failed(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    litellm.fail_next["/key/generate"] = 503
    r = await client.post(
        f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=idp.headers("alice")
    )
    assert r.status_code == 502
    listed = (
        await client.get(f"/api/v1/departments/{dept}/tokens", headers=idp.headers("alice"))
    ).json()
    assert [t["status"] for t in listed] == ["failed"]


async def test_revoke_keeps_token_active_when_gateway_fails(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    ha = idp.headers("alice")
    token = (
        await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=ha)
    ).json()
    litellm.fail_next["/key/delete"] = 500
    assert (
        await client.post(f"/api/v1/tokens/{token['id']}/revoke", headers=ha)
    ).status_code == 502
    listed = (await client.get(f"/api/v1/departments/{dept}/tokens", headers=ha)).json()
    assert listed[0]["status"] == "active"
    assert len(litellm.keys) == 1


async def test_every_write_is_audited_and_chain_verifies(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    ha = idp.headers("alice")
    token = (
        await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=ha)
    ).json()
    await client.post(f"/api/v1/tokens/{token['id']}/revoke", headers=ha)
    # 部门 + 2 员工 + 角色 + 签发 + 吊销
    assert (await client.get("/api/v1/audit/verify", headers=ha)).status_code == 403
    report = (
        await client.get("/api/v1/audit/verify", headers=idp.headers("aud", ["auditor"]))
    ).json()
    assert report["ok"] is True and report["checked"] == 6


async def _pending_token_id(client: httpx.AsyncClient, dept: str, h: dict[str, str]) -> str:
    listed = (await client.get(f"/api/v1/departments/{dept}/tokens", headers=h)).json()
    (pending,) = [t for t in listed if t["status"] == "pending"]
    return str(pending["id"])


async def test_revoke_during_issuance_wins(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    ha = idp.headers("alice")
    hb = idp.headers("bob")

    async def revoke_meanwhile() -> None:
        token_id = await _pending_token_id(client, dept, hb)
        r = await client.post(f"/api/v1/tokens/{token_id}/revoke", headers=hb)
        assert r.json()["status"] == "revoked"

    litellm.during_generate = revoke_meanwhile
    r = await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=ha)
    assert r.status_code == 409
    assert litellm.keys == {}  # 刚签发的 key 已被删掉
    listed = (await client.get(f"/api/v1/departments/{dept}/tokens", headers=ha)).json()
    assert [t["status"] for t in listed] == ["revoked"]


async def test_issue_timeout_after_key_created_cleans_up(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    """LiteLLM 已建出 key 但响应丢失：不得留下门户不知道的可用 key。"""
    dept, _, _ = await _setup_dept(client, idp)
    litellm.lose_response["/key/generate"] = httpx.ReadTimeout("lost")
    ha = idp.headers("alice")
    r = await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=ha)
    assert r.status_code == 502
    assert litellm.keys == {}
    listed = (await client.get(f"/api/v1/departments/{dept}/tokens", headers=ha)).json()
    assert [t["status"] for t in listed] == ["failed"]


async def test_issue_cleanup_failure_leaves_pending_for_reconciler(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept, _, _ = await _setup_dept(client, idp)
    litellm.lose_response["/key/generate"] = httpx.ReadTimeout("lost")
    litellm.fail_next["/key/list"] = 503
    ha = idp.headers("alice")
    r = await client.post(f"/api/v1/departments/{dept}/tokens", json={"alias": "x"}, headers=ha)
    assert r.status_code == 502
    listed = (await client.get(f"/api/v1/departments/{dept}/tokens", headers=ha)).json()
    assert [t["status"] for t in listed] == ["pending"]
    assert len(litellm.keys) == 1  # 留给对账任务删除
