"""验证 customer realm 与门户的客户注册（方案 5.1、5.10、ADR-0011）。

1. 在 customer realm 的真实注册页自助注册（授权码＋PKCE），换到访问令牌
2. 门户认出这是客户账号：/me 的 realm 为 customer、没有任何平台角色、尚无成员身份
3. 自助注册客户组织：组织为待开户、预付费、标准等级，本人成为管理员
4. 客户账号碰不到员工侧接口：价目表、客户组织列表 403

用法：python customer_signup_probe.py <keycloak 基址> <管理员用户名> <管理员口令>
      <redirect_uri> <门户基址>
"""

import secrets
import sys

import httpx
from kc_browser import Browser, admin_token, fail

REALM = "customer"


def main(base: str, admin_user: str, admin_password: str, redirect_uri: str, portal: str) -> None:
    base, portal = base.rstrip("/"), portal.rstrip("/")
    http = httpx.Client(timeout=30)
    email = f"e2e-cust-{secrets.token_hex(4)}@e2e.local"
    browser = Browser(base, redirect_uri, REALM)
    page = browser.start("registrations")
    password = secrets.token_urlsafe(16)
    r = browser.post(
        browser.form_action(page),
        {
            "email": email,
            "firstName": "E2E",
            "lastName": "Customer",
            "password": password,
            "password-confirm": password,
        },
    )
    code = browser.code_from(r)
    if not code:
        fail("自助注册后没有拿到授权码", r)
    access = str(browser.exchange(code)["access_token"])
    print("ok: customer realm 自助注册并登录")

    headers = {"Authorization": f"Bearer {access}"}
    admin_headers = {
        "Authorization": f"Bearer {admin_token(http, base, admin_user, admin_password)}"
    }
    try:
        me = http.get(f"{portal}/api/v1/me", headers=headers)
        if me.status_code != 200:
            fail("门户不接受 customer realm 的令牌", me)
        body = me.json()
        if body["realm"] != "customer" or body["platform_roles"] or body["member"] is not None:
            fail(f"/me 不符合预期：{body}")

        r = http.post(
            f"{portal}/api/v1/customer-orgs",
            json={"org_name": "E2E 科技", "display_name": "E2E"},
            headers=headers,
        )
        if r.status_code != 201:
            fail("自助注册客户组织失败", r)
        org = r.json()
        if (org["status"], org["billing_mode"], org["price_tier"]) != (
            "pending",
            "prepaid",
            "standard",
        ):
            fail(f"新客户组织状态不符合预期：{org}")
        member = http.get(f"{portal}/api/v1/me", headers=headers).json()["member"]
        if member is None or (member["customer_org_id"], member["role"]) != (
            org["id"],
            "org_admin",
        ):
            fail(f"注册人没有成为客户组织管理员：{member}")
        print("ok: 客户组织自助注册，待开户，注册人为管理员")

        for path in ("/api/v1/price-books", "/api/v1/customer-orgs"):
            r = http.get(f"{portal}{path}", headers=headers)
            if r.status_code != 403:
                fail(f"客户账号访问 {path} 未被拒绝", r)
        print("ok: 客户账号没有员工侧权限")
    finally:
        users = http.get(
            f"{base}/admin/realms/{REALM}/users",
            params={"email": email, "exact": "true"},
            headers=admin_headers,
        ).json()
        for user in users:
            http.delete(f"{base}/admin/realms/{REALM}/users/{user['id']}", headers=admin_headers)


if __name__ == "__main__":
    if len(sys.argv) != 6:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
