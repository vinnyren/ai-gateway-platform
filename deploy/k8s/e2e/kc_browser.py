"""e2e 探针共用：在集群内驱动 Keycloak 的真实浏览器登录 / 注册流程（授权码＋PKCE）。

Keycloak 生成的表单地址用对外主机名，这里统一改写到传入的基址，以便在集群内直连服务；
会话 cookie 带 Secure 标记，明文直连时 httpx 不会回送，所以自己维护 cookie。
只依赖标准库与 httpx（门户镜像内已有）。run.sh 把本文件与探针一起拷进门户 API 的 Pod 再运行。
"""

import base64
import hashlib
import html
import re
import secrets
from typing import NoReturn
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import httpx

CLIENT = "portal-web"


def fail(message: str, response: httpx.Response | None = None) -> NoReturn:
    if response is not None:
        print(f"HTTP {response.status_code} {response.url}\n{response.text[:1500]}")
    raise SystemExit(f"FAIL: {message}")


class Browser:
    def __init__(self, base: str, redirect_uri: str, realm: str) -> None:
        self.base = base.rstrip("/")
        self.redirect_uri = redirect_uri
        self.realm = realm
        self.http = httpx.Client(follow_redirects=False, timeout=30)
        self.cookies: dict[str, str] = {}
        self.verifier = ""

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

    def start(self, endpoint: str = "auth") -> httpx.Response:
        """开始授权码＋PKCE 登录；endpoint="registrations" 时直接进入注册页。"""
        self.cookies.clear()
        self.verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest())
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
        r = self.request(
            "GET", f"{self.base}/realms/{self.realm}/protocol/openid-connect/{endpoint}?{query}"
        )
        if r.status_code != 200 or 'name="password"' not in r.text:
            fail("没有出现口令登录或注册页", r)
        return r

    def exchange(self, code: str) -> dict[str, object]:
        """用授权码与 PKCE verifier 换令牌。"""
        r = self.http.post(
            f"{self.base}/realms/{self.realm}/protocol/openid-connect/token",
            data={
                "grant_type": "authorization_code",
                "client_id": CLIENT,
                "code": code,
                "redirect_uri": self.redirect_uri,
                "code_verifier": self.verifier,
            },
        )
        if r.status_code != 200:
            fail("授权码换令牌失败", r)
        tokens: dict[str, object] = r.json()
        return tokens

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
