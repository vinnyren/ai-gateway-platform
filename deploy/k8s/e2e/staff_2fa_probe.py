"""验证 staff realm 强制 2FA（方案 5.10）：走一遍真实的浏览器登录流程。

1. 新建员工账号（只有口令），授权码＋PKCE 登录：口令通过后必须先绑定 TOTP，拿不到授权码
2. 用页面给出的密钥绑定 TOTP 后才拿到授权码
3. 再次登录：口令之后要求输入动态码，错误的码被拒，正确的码换到授权码

用法：python staff_2fa_probe.py <keycloak 基址> <管理员用户名> <管理员口令> <redirect_uri>
只依赖标准库与 httpx（门户镜像内已有）。Keycloak 生成的表单地址用对外主机名，
这里统一改写到传入的基址，以便在集群内直连服务；会话 cookie 带 Secure 标记，
明文直连时 httpx 不会回送，所以自己维护 cookie。
"""

import base64
import hashlib
import hmac
import html
import re
import secrets
import struct
import sys
import time
from typing import NoReturn
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import httpx

REALM = "staff"
CLIENT = "portal-web"


def fail(message: str, response: httpx.Response | None = None) -> NoReturn:
    if response is not None:
        print(f"HTTP {response.status_code} {response.url}\n{response.text[:1500]}")
    raise SystemExit(f"FAIL: {message}")


def totp(secret: str, at: float, period: int = 30, digits: int = 6) -> str:
    """RFC 6238，HmacSHA1。Keycloak 表单里的 totpSecret 是原始密钥串（页面上展示给用户的是
    它的 base32 编码），HMAC 的密钥就是这个串的字节。"""
    key = secret.encode()
    mac = hmac.new(key, struct.pack(">Q", int(at // period)), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset : offset + 4])[0] & 0x7FFFFFFF) % 10**digits
    return f"{code:0{digits}d}"


class Browser:
    def __init__(self, base: str, redirect_uri: str) -> None:
        self.base = base.rstrip("/")
        self.redirect_uri = redirect_uri
        self.http = httpx.Client(follow_redirects=False, timeout=30)
        self.cookies: dict[str, str] = {}

    def request(self, method: str, url: str, **kwargs: object) -> httpx.Response:
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        r = self.http.request(method, url, headers=headers, **kwargs)  # type: ignore[arg-type]
        for raw in r.headers.get_list("set-cookie"):
            name, _, rest = raw.partition("=")
            value = rest.split(";", 1)[0]
            if value and "max-age=0" not in raw.lower():
                self.cookies[name.strip()] = value
            else:
                self.cookies.pop(name.strip(), None)
        return r

    def post(self, url: str, data: dict[str, str]) -> httpx.Response:
        """提交表单，并跟随 Keycloak 内部的跳转（如转到 required action 页面），
        跳回门户 redirect_uri 时停下，由调用方取授权码。"""
        r = self.request("POST", url, data=data)
        while r.status_code in (302, 303) and not self.code_from(r):
            location = r.headers.get("location", "")
            if location.startswith(self.redirect_uri):
                break
            r = self.request("GET", self.rebase(location))
        return r

    def rebase(self, url: str) -> str:
        url = html.unescape(url)
        parts, base = urlsplit(url), urlsplit(self.base)
        return urlunsplit((base.scheme, base.netloc, parts.path, parts.query, ""))

    def form_action(self, response: httpx.Response) -> str:
        match = re.search(r'<form[^>]*action="([^"]+)"', response.text)
        if not match:
            fail("页面上没有表单", response)
        return self.rebase(match.group(1))

    def code_from(self, response: httpx.Response) -> str | None:
        location = str(response.headers.get("location", ""))
        if response.status_code in (302, 303) and location.startswith(self.redirect_uri):
            codes = parse_qs(urlsplit(location).query).get("code")
            return codes[0] if codes else None
        return None

    def start(self) -> httpx.Response:
        self.cookies.clear()
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        query = urlencode(
            {
                "client_id": CLIENT,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": "openid",
                "state": secrets.token_hex(8),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        r = self.request("GET", f"{self.base}/realms/{REALM}/protocol/openid-connect/auth?{query}")
        if r.status_code != 200 or 'name="password"' not in r.text:
            fail("没有出现口令登录页", r)
        return r

    def password(self, page: httpx.Response, username: str, password: str) -> httpx.Response:
        return self.post(self.form_action(page), {"username": username, "password": password})


def admin_token(http: httpx.Client, base: str, user: str, password: str) -> str:
    r = http.post(
        f"{base}/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": user,
            "password": password,
        },
    )
    if r.status_code != 200:
        fail("取不到管理员令牌", r)
    return str(r.json()["access_token"])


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
        browser = Browser(base, redirect_uri)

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
