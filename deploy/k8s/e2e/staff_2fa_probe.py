"""验证 staff realm 强制 2FA（方案 5.10）：走一遍真实的浏览器登录流程。

1. 新建员工账号（只有口令），授权码＋PKCE 登录：口令通过后必须先绑定 TOTP，拿不到授权码
2. 用页面给出的密钥绑定 TOTP 后才拿到授权码
3. 再次登录：口令之后要求输入动态码，错误的码被拒，正确的码换到授权码

用法：python staff_2fa_probe.py <keycloak 基址> <管理员用户名> <管理员口令> <redirect_uri>
浏览器流程见同目录 kc_browser.py。
"""

import hashlib
import hmac
import html
import re
import secrets
import struct
import sys
import time
from urllib.parse import urlsplit

import httpx
from kc_browser import Browser, admin_token, fail

REALM = "staff"


def totp(secret: str, at: float, period: int = 30, digits: int = 6) -> str:
    """RFC 6238，HmacSHA1。Keycloak 表单里的 totpSecret 是原始密钥串（页面上展示给用户的是
    它的 base32 编码），HMAC 的密钥就是这个串的字节。"""
    key = secret.encode()
    mac = hmac.new(key, struct.pack(">Q", int(at // period)), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF) % 10**digits
    return f"{code:0{digits}d}"


def main(base: str, admin_user: str, admin_password: str, redirect_uri: str) -> None:
    base = base.rstrip("/")
    http = httpx.Client(timeout=30)
    headers = {"Authorization": f"Bearer {admin_token(http, base, admin_user, admin_password)}"}
    realm = http.get(f"{base}/admin/realms/{REALM}", headers=headers).json()
    if realm.get("browserFlow") != "browser-2fa":
        fail(f"staff realm 浏览器流程不是 browser-2fa：{realm.get('browserFlow')}")

    username = f"e2e-2fa-{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(16)
    r = http.post(
        f"{base}/admin/realms/{REALM}/users",
        headers=headers,
        json={
            "username": username,
            "email": f"{username}@e2e.local",
            "firstName": "E2E",
            "lastName": "TwoFactor",
            "enabled": True,
            "emailVerified": True,
            "credentials": [{"type": "password", "value": password, "temporary": False}],
        },
    )
    if r.status_code != 201:
        fail("建测试账号失败", r)
    user_url = r.headers["location"]
    if not user_url.startswith(base):
        user_url = base + urlsplit(user_url).path
    try:
        browser = Browser(base, redirect_uri, REALM)

        # 1. 只有口令：必须先绑定 TOTP
        r = browser.password(browser.start(), username, password)
        if browser.code_from(r):
            fail("只凭口令就拿到了授权码，2FA 未强制")
        if r.status_code != 200 or 'name="totpSecret"' not in r.text:
            fail("口令通过后没有要求绑定 TOTP", r)
        secret = re.search(r'name="totpSecret"[^>]*value="([^"]+)"', r.text)
        if secret is None:
            secret = re.search(r'value="([^"]+)"[^>]*name="totpSecret"', r.text)
        if secret is None:
            fail("绑定页面上没有 TOTP 密钥", r)
        totp_secret = html.unescape(secret.group(1))
        print("ok: 仅口令无法登录，被要求绑定 TOTP")

        # 2. 绑定 TOTP 后拿到授权码
        r = browser.post(
            browser.form_action(r),
            {"totp": totp(totp_secret, time.time()), "totpSecret": totp_secret, "userLabel": "e2e"},
        )
        if not browser.code_from(r):
            fail("绑定 TOTP 后仍未拿到授权码", r)
        print("ok: 绑定 TOTP 后登录成功")

        # 3. 再次登录：口令之后要求动态码；错误的码被拒，正确的码通过
        r = browser.password(browser.start(), username, password)
        if browser.code_from(r) or r.status_code != 200 or 'name="otp"' not in r.text:
            fail("再次登录时口令之后没有要求动态码", r)
        r = browser.post(browser.form_action(r), {"otp": "000000"})
        if browser.code_from(r) or 'name="otp"' not in r.text:
            fail("错误的动态码没有被拒绝", r)
        # 同一时间窗的码不能重复使用，取下一窗口的码（在 otpPolicyLookAheadWindow 容忍范围内）
        r = browser.post(browser.form_action(r), {"otp": totp(totp_secret, time.time() + 30)})
        if not browser.code_from(r):
            fail("正确的动态码没有换到授权码", r)
        print("ok: 再次登录必须输入动态码，错误的码被拒")
    finally:
        http.delete(user_url, headers=headers)


if __name__ == "__main__":
    if len(sys.argv) != 5:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
