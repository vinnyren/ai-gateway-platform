"""后台权限（ADR-0022）：菜单下发、自定义角色、防提权、账号停用、数据范围、部门树与员工管理。"""

import httpx
from portal_fakes import FakeIdP, FakeLiteLLM

from portal_api.authz import load_enforcer
from portal_api.console_menu import GRANTABLE, POINTS

ADMIN = "admin-sub"


def _admin(idp: FakeIdP) -> dict[str, str]:
    return idp.headers(ADMIN, ["platform_admin"])


async def _account(client: httpx.AsyncClient, idp: FakeIdP, sub: str) -> str:
    """登录一次（/me）登记账号，返回账号 id。"""
    assert (await client.get("/api/v1/me", headers=idp.headers(sub))).status_code == 200
    r = await client.get("/api/v1/staff/accounts", params={"q": sub}, headers=_admin(idp))
    assert r.status_code == 200, r.text
    return str(next(a["id"] for a in r.json()["items"] if a["idp_subject"] == sub))


def test_menu_covers_policy() -> None:
    """policy.csv 里员工侧角色的每个功能点都在目录里，自定义角色才能勾到。"""
    enforcer = load_enforcer()
    staff_roles = {"platform_admin", "finance", "operations", "auditor", "compliance"}
    staff_roles |= {"dept_admin", "dept_member"}
    customer_only = {"payment:create_own", "redeem:use", "refund:request_own", "plan:purchase"}
    customer_only |= {"kyc:submit", "moderation:read_own", "customer_org:manage_contact"}
    missing = {
        f"{obj}:{act}"
        for role in staff_roles
        for _, obj, act in enforcer.get_permissions_for_user(role)
        if f"{obj}:{act}" not in POINTS and f"{obj}:{act}" not in customer_only
    }
    assert missing == set()
    assert "staff_role:manage" not in GRANTABLE and "staff_account:manage" not in GRANTABLE


async def test_menus_follow_permissions(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    ops = (
        await client.get("/api/v1/console/menus", headers=idp.headers("o", ["operations"]))
    ).json()
    keys = {n["key"] for root in ops for n in _flatten(root)}
    assert "ops.customer-orgs" in keys and "ops.roles" not in keys
    me = (await client.get("/api/v1/me", headers=idp.headers("o", ["operations"]))).json()
    assert "customer_org:open" in me["permissions"] and "refund:approve" not in me["permissions"]
    nobody = await client.get("/api/v1/console/menus", headers=idp.headers("n"))
    assert nobody.json() == []
    admin = (await client.get("/api/v1/console/menus", headers=_admin(idp))).json()
    assert {"ops.roles", "control.departments"} <= {n["key"] for r in admin for n in _flatten(r)}


def _flatten(node: dict) -> list[dict]:  # type: ignore[type-arg]
    return [node] + [x for c in node["children"] for x in _flatten(c)]


async def test_custom_role_lifecycle(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    h = _admin(idp)
    await _account(client, idp, ADMIN)
    clerk = await _account(client, idp, "clerk")
    clerk_h = idp.headers("clerk")
    assert (await client.get("/api/v1/customer-orgs", headers=clerk_h)).status_code == 403

    # 不可授予的功能点 422；操作者自己没有的功能点（查看证件明文只属于合规）403
    bad = {"code": "x_admin", "name": "X", "permissions": ["staff_role:manage"]}
    assert (await client.post("/api/v1/staff/roles", json=bad, headers=h)).status_code == 422
    escalate = {"code": "revealer", "name": "看证件", "permissions": ["kyc:reveal"]}
    assert (await client.post("/api/v1/staff/roles", json=escalate, headers=h)).status_code == 403
    reserved = {"code": "finance", "name": "F", "permissions": []}
    assert (await client.post("/api/v1/staff/roles", json=reserved, headers=h)).status_code == 422

    body = {
        "code": "cs_viewer",
        "name": "客服只读",
        "permissions": ["customer_org:read", "approval:read"],
    }
    r = await client.post("/api/v1/staff/roles", json=body, headers=h)
    assert r.status_code == 201, r.text
    role = r.json()
    assert role["permissions"] == ["approval:read", "customer_org:read"]
    dup = await client.post("/api/v1/staff/roles", json=body, headers=h)
    assert dup.status_code == 409

    url = f"/api/v1/staff/roles/{role['id']}/members"
    r = await client.post(url, json={"account_ids": [clerk]}, headers=h)
    assert r.status_code == 200 and r.json()["member_count"] == 1
    assert (await client.get("/api/v1/customer-orgs", headers=clerk_h)).status_code == 200
    me = (await client.get("/api/v1/me", headers=clerk_h)).json()
    assert set(me["permissions"]) == {"customer_org:read", "approval:read"}
    menus = (await client.get("/api/v1/console/menus", headers=clerk_h)).json()
    assert {n["key"] for r in menus for n in _flatten(r)} >= {"ops.customer-orgs", "ops.approvals"}

    # 不能改自己的角色
    me_id = await _account(client, idp, ADMIN)
    r = await client.post(url, json={"account_ids": [me_id]}, headers=h)
    assert r.status_code == 403
    # 非 platform_admin 不能管理角色
    r = await client.post(
        url, json={"account_ids": [clerk]}, headers=idp.headers("o", ["operations"])
    )
    assert r.status_code == 403

    # 编辑权限后即时生效
    patch = {"permissions": ["approval:read"]}
    r = await client.patch(f"/api/v1/staff/roles/{role['id']}", json=patch, headers=h)
    assert r.status_code == 200
    assert (await client.get("/api/v1/customer-orgs", headers=clerk_h)).status_code == 403

    r = await client.post(f"{url}/remove", json={"account_ids": [clerk]}, headers=h)
    assert r.json()["member_count"] == 0
    assert (await client.delete(f"/api/v1/staff/roles/{role['id']}", headers=h)).status_code == 204
    assert (await client.get("/api/v1/staff/roles", headers=h)).json() == []

    events = await client.get(
        "/api/v1/audit/events", params={"resource_type": "staff_role"}, headers=h
    )
    actions = {e["action"] for e in events.json()["items"]}
    assert {"staff_role.create", "staff_role.update", "staff_role.delete"} <= actions


async def test_disabled_account_loses_all_roles(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    h = _admin(idp)
    ops_h = idp.headers("ops-1", ["operations"])
    ops = await _account(client, idp, "ops-1")
    assert (await client.get("/api/v1/customer-orgs", headers=ops_h)).status_code == 200
    r = await client.post(
        f"/api/v1/staff/accounts/{ops}/disable", json={"reason": "离岗"}, headers=h
    )
    assert r.status_code == 200 and r.json()["disabled"]
    assert (await client.get("/api/v1/customer-orgs", headers=ops_h)).status_code == 403
    me = (await client.get("/api/v1/me", headers=ops_h)).json()
    assert me["account_disabled"] and me["permissions"] == []
    me_id = await _account(client, idp, ADMIN)
    r = await client.post(
        f"/api/v1/staff/accounts/{me_id}/disable", json={"reason": "x"}, headers=h
    )
    assert r.status_code == 403
    r = await client.post(
        f"/api/v1/staff/accounts/{ops}/enable", json={"reason": "回岗"}, headers=h
    )
    assert not r.json()["disabled"]
    assert (await client.get("/api/v1/customer-orgs", headers=ops_h)).status_code == 200
    listed = await client.get("/api/v1/staff/accounts", params={"disabled": False}, headers=h)
    row = next(a for a in listed.json()["items"] if a["idp_subject"] == "ops-1")
    assert row["idp_roles"] == ["operations"] and row["last_login_at"]


async def _tree(client: httpx.AsyncClient, h: dict[str, str]) -> tuple[str, str, str]:
    """部门 A（上级）→ B（下级），另有 C。"""
    ids = []
    for name in ("A", "B", "C"):
        r = await client.post("/api/v1/departments", json={"name": name}, headers=h)
        ids.append(r.json()["id"])
    a, b, c = ids
    r = await client.patch(f"/api/v1/departments/{b}", json={"parent_id": a}, headers=h)
    assert r.status_code == 200 and r.json()["parent_id"] == a
    return a, b, c


async def test_department_tree_and_scope(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    h = _admin(idp)
    a, b, c = await _tree(client, h)
    # 成环 422；改名同步 team
    r = await client.patch(f"/api/v1/departments/{a}", json={"parent_id": b}, headers=h)
    assert r.status_code == 422
    r = await client.patch(f"/api/v1/departments/{c}", json={"name": "C2"}, headers=h)
    assert r.json()["name"] == "C2"

    r = await client.post(
        f"/api/v1/departments/{a}/employees",
        json={"idp_subject": "lead", "display_name": "Lead"},
        headers=h,
    )
    assert r.status_code == 201
    lead = await _account(client, idp, "lead")
    lead_h = idp.headers("lead")
    for name, scope in (("tree", "department_tree"), ("own", "department")):
        role = (
            await client.post(
                "/api/v1/staff/roles",
                json={
                    "code": f"hr_{name}",
                    "name": f"人事{name}",
                    "data_scope": scope,
                    "permissions": ["employee:manage", "department:read"],
                },
                headers=h,
            )
        ).json()
        assert role.get("scoped_permissions") == ["department:read", "employee:manage"], role
        await client.post(
            f"/api/v1/staff/roles/{role['id']}/members", json={"account_ids": [lead]}, headers=h
        )
        if name == "tree":
            tree_role = role["id"]

    # 本部门及下属：A、B 可管，C 不行
    assert (
        await client.get(f"/api/v1/departments/{b}/employees", headers=lead_h)
    ).status_code == 200
    assert (
        await client.get(f"/api/v1/departments/{c}/employees", headers=lead_h)
    ).status_code == 403
    visible = {d["id"] for d in (await client.get("/api/v1/departments", headers=lead_h)).json()}
    assert visible == {a, b}
    page = (await client.get("/api/v1/employees", headers=lead_h)).json()
    assert [e["display_name"] for e in page["items"]] == ["Lead"] and page["total"] == 1

    # 撤掉「本部门及下属」，只剩「本部门」：B 不再可管
    await client.post(
        f"/api/v1/staff/roles/{tree_role}/members/remove", json={"account_ids": [lead]}, headers=h
    )
    assert (
        await client.get(f"/api/v1/departments/{b}/employees", headers=lead_h)
    ).status_code == 403
    assert (
        await client.get(f"/api/v1/departments/{a}/employees", headers=lead_h)
    ).status_code == 200


async def test_employee_move_and_disable(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    h = _admin(idp)
    a, b, _ = await _tree(client, h)
    emp = (
        await client.post(
            f"/api/v1/departments/{a}/employees",
            json={"idp_subject": "eve", "display_name": "Eve"},
            headers=h,
        )
    ).json()
    eve_h = idp.headers("eve")
    tok = await client.post(f"/api/v1/departments/{a}/tokens", json={"alias": "t"}, headers=eve_h)
    assert tok.status_code == 201, tok.text

    # 有有效令牌不能调动
    r = await client.patch(f"/api/v1/employees/{emp['id']}", json={"department_id": b}, headers=h)
    assert r.status_code == 409
    page = (await client.get("/api/v1/employees", params={"department_id": a}, headers=h)).json()
    assert page["items"][0]["active_tokens"] == 1

    r = await client.post(
        f"/api/v1/employees/{emp['id']}/disable", json={"reason": "调岗"}, headers=h
    )
    assert r.status_code == 200 and r.json()["status"] == "disabled"
    assert not litellm.keys
    r = await client.post(
        f"/api/v1/employees/{emp['id']}/enable", json={"reason": "回来"}, headers=h
    )
    assert r.json()["status"] == "active"
    r = await client.patch(
        f"/api/v1/employees/{emp['id']}",
        json={"department_id": b, "display_name": "Eve2"},
        headers=h,
    )
    assert r.status_code == 200 and r.json()["department_id"] == b
    # 按上级部门检索默认含下级
    page = (await client.get("/api/v1/employees", params={"department_id": a}, headers=h)).json()
    assert [e["display_name"] for e in page["items"]] == ["Eve2"]

    # 部门管理员任免与撤销
    r = await client.post(
        f"/api/v1/departments/{b}/role-bindings",
        json={"employee_id": emp["id"], "role": "dept_admin"},
        headers=h,
    )
    binding = r.json()["id"]
    listed = (await client.get(f"/api/v1/departments/{b}/role-bindings", headers=h)).json()
    assert [x["id"] for x in listed] == [binding]
    r = await client.delete(f"/api/v1/departments/{b}/role-bindings/{binding}", headers=h)
    assert r.status_code == 204


async def test_disabled_account_loses_department_fallbacks(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    """列表接口的部门兜底（员工、部门、审批）同样不给停用账号放行；不能任命自己。"""
    h = _admin(idp)
    a, _, _ = await _tree(client, h)
    boss = (
        await client.post(
            f"/api/v1/departments/{a}/employees",
            json={"idp_subject": "boss", "display_name": "Boss"},
            headers=h,
        )
    ).json()
    r = await client.post(
        f"/api/v1/departments/{a}/role-bindings",
        json={"employee_id": boss["id"], "role": "dept_admin"},
        headers=h,
    )
    assert r.status_code == 201
    boss_h = idp.headers("boss")
    budget = {"amount_micros": 1_000_000, "period": "1mo", "reason": "扩容"}
    r = await client.post(f"/api/v1/departments/{a}/budget-requests", json=budget, headers=boss_h)
    assert r.status_code == 201, r.text
    assert (await client.get("/api/v1/employees", headers=boss_h)).json()["total"] == 1
    assert [d["id"] for d in (await client.get("/api/v1/departments", headers=boss_h)).json()] == [
        a
    ]
    assert len((await client.get("/api/v1/approvals", headers=boss_h)).json()) == 1

    # 部门管理员也不能任命自己（任免权只有内置角色才有，见下）
    admin_emp = (
        await client.post(
            f"/api/v1/departments/{a}/employees",
            json={"idp_subject": ADMIN, "display_name": "Admin"},
            headers=h,
        )
    ).json()
    r = await client.post(
        f"/api/v1/departments/{a}/role-bindings",
        json={"employee_id": admin_emp["id"], "role": "dept_admin"},
        headers=h,
    )
    assert r.status_code == 403
    bad = {"code": "appointer", "name": "任免", "permissions": ["role_binding:manage"]}
    assert (await client.post("/api/v1/staff/roles", json=bad, headers=h)).status_code == 422

    boss_account = await _account(client, idp, "boss")
    r = await client.post(
        f"/api/v1/staff/accounts/{boss_account}/disable", json={"reason": "停职"}, headers=h
    )
    assert r.status_code == 200
    assert (await client.get("/api/v1/employees", headers=boss_h)).status_code == 403
    assert (await client.get("/api/v1/departments", headers=boss_h)).json() == []
    assert (await client.get("/api/v1/approvals", headers=boss_h)).json() == []


async def test_scoped_role_sees_department_approvals(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    """按数据范围授予「发起预算申请」的员工，看得到本部门的审批单（含自己提交的），看不到别的部门。"""
    h = _admin(idp)
    a, _, c = await _tree(client, h)
    for dept, sub in ((a, "req"), (c, "other")):
        r = await client.post(
            f"/api/v1/departments/{dept}/employees",
            json={"idp_subject": sub, "display_name": sub},
            headers=h,
        )
        assert r.status_code == 201
    req = await _account(client, idp, "req")
    role = (
        await client.post(
            "/api/v1/staff/roles",
            json={
                "code": "budget_req",
                "name": "预算申请",
                "data_scope": "department",
                "permissions": ["budget:request"],
            },
            headers=h,
        )
    ).json()
    await client.post(
        f"/api/v1/staff/roles/{role['id']}/members", json={"account_ids": [req]}, headers=h
    )
    budget = {"amount_micros": 2_000_000, "period": "1mo", "reason": "新项目"}
    req_h = idp.headers("req")
    mine = await client.post(f"/api/v1/departments/{a}/budget-requests", json=budget, headers=req_h)
    assert mine.status_code == 201, mine.text
    theirs = await client.post(f"/api/v1/departments/{c}/budget-requests", json=budget, headers=h)
    assert theirs.status_code == 201, theirs.text
    listed = {x["id"] for x in (await client.get("/api/v1/approvals", headers=req_h)).json()}
    assert listed == {mine.json()["id"]}


async def test_workspace_unified_menu_and_identity(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    async def paths(headers: dict[str, str]) -> set[str]:
        tree = (await client.get("/api/v1/console/menus", headers=headers)).json()
        assert len(tree) == 1 and tree[0]["path"] == "/admin"
        items = [n["path"] for n in _flatten(tree[0]) if not n["children"]]
        assert len(items) == len(set(items))
        assert all(path.startswith("/admin/") for path in items)
        return set(items)

    admin = await paths(_admin(idp))
    assert {
        "/admin/approvals",
        "/admin/departments",
        "/admin/channels",
        "/admin/governance",
        "/admin/insights",
    } <= admin
    assert not any("/my/" in path for path in admin)
    ops = await paths(idp.headers("o", ["operations"]))
    assert "/admin/insights" in ops and "/admin/governance" not in ops
    customer = idp.customer_headers(ADMIN)
    assert (await client.get("/api/v1/console/menus", headers=customer)).json() == []
    registered = await client.post(
        "/api/v1/customer-orgs",
        headers=customer,
        json={"org_name": "示例云", "display_name": "示例"},
    )
    assert registered.status_code == 201
    account = await paths(customer)
    assert len(account) == 8 and "/admin/my/billing" in account and admin.isdisjoint(account)
    assert (await client.get("/api/v1/approvals", headers=customer)).status_code == 403


async def test_unified_global_grants_require_all_scope(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    body = {
        "code": "fin_observer",
        "name": "复核",
        "permissions": ["governance:read"],
        "data_scope": "department",
    }
    assert (
        await client.post("/api/v1/staff/roles", json=body, headers=_admin(idp))
    ).status_code == 422
    body["data_scope"] = "all"
    result = await client.post("/api/v1/staff/roles", json=body, headers=_admin(idp))
    assert result.status_code == 201
    path = "/api/v1/staff/roles/" + result.json()["id"]
    assert (
        await client.patch(path, headers=_admin(idp), json={"data_scope": "department_tree"})
    ).status_code == 422


async def test_scoped_apps_and_transfer(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    h = _admin(idp)
    a, b, c = await _tree(client, h)
    home, team, other = [f"/api/v1/departments/{d}" for d in (a, b, c)]
    person = (
        await client.post(
            home + "/employees", json={"idp_subject": "move", "display_name": "move"}, headers=h
        )
    ).json()
    member = idp.headers("move")
    assign = {"employee_id": person["id"], "role": "dept_admin"}
    assert (await client.post(team + "/role-bindings", headers=h, json=assign)).status_code == 201
    workspace = (await client.get(home + "/workspace", headers=member)).json()
    assert "project:manage" not in workspace["permissions"]
    assert (
        "project:manage"
        in (await client.get(team + "/workspace", headers=member)).json()["permissions"]
    )
    assert (await client.get(other + "/workspace", headers=member)).status_code == 403
    first, second = [
        (await client.post(team + "/projects", json={"name": name}, headers=member)).json()["id"]
        for name in ("one", "two")
    ]
    payload = {"project_id": first, "name": " api "}
    assert (
        await client.post(home + "/applications", json=payload, headers=member)
    ).status_code == 403
    assert (await client.post(home + "/applications", json=payload, headers=h)).status_code == 404
    created = (await client.post(team + "/applications", json=payload, headers=member)).json()
    assert created["name"] == "api"
    assert (await client.post(team + "/applications", json=payload, headers=h)).status_code == 409
    employee = (
        await client.post(
            team + "/employees", json={"idp_subject": "receiver", "display_name": "R"}, headers=h
        )
    ).json()
    token = {"employee_id": employee["id"], "alias": "app1", "application_id": created["id"]}
    for project_id in (None, second):
        assert (
            await client.post(team + "/tokens", json=token | {"project_id": project_id}, headers=h)
        ).status_code == 404
    ok = await client.post(team + "/tokens", json=token | {"project_id": first}, headers=h)
    assert ok.status_code == 201 and ok.json()["application_id"] == created["id"]
    path = "/api/v1/employees/" + person["id"]
    assert (await client.patch(path, headers=h, json={"department_id": c})).status_code == 200
    for route in (home, team):
        assert (await client.get(route + "/workspace", headers=member)).status_code == 403
    assert (await client.get(other + "/workspace", headers=member)).status_code == 200
    assert (
        await client.post(path + "/disable", headers=h, json={"reason": "离职"})
    ).status_code == 200
    assert (await client.post(team + "/role-bindings", headers=h, json=assign)).status_code == 404
