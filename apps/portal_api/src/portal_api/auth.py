"""OIDC 认证：校验 Keycloak 签发的 JWT（ADR-0011）。

门户只信任 JWT；从 issuer 推出 realm。两个 realm 共用同一套校验代码，按令牌的 iss 选校验器：

- staff：从 realm_access.roles 取平台级角色
- customer：开放注册，任何人都能拿到令牌，所以令牌里的角色一律不认，
  客户侧的角色只来自门户库（成员表）
"""

import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import jwt
from fastapi import HTTPException, Request, status

STAFF_REALM = "staff"
CUSTOMER_REALM = "customer"

PLATFORM_ROLES = frozenset({"platform_admin", "finance", "operations", "auditor", "compliance"})

JwksFetcher = Callable[[], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    realm: str
    platform_roles: frozenset[str]
    name: str | None = None
    # 只取 IdP 已验证过的邮箱（email_verified 为真），否则为空
    email: str | None = None
    groups: tuple[str, ...] = ()
    mfa: bool = False
    session_id: str = ""
    stable: bool = False
    expires_at: datetime | None = None
    recovery: bool = False


class AuthError(Exception):
    pass


def _verified_email(claims: dict[str, Any]) -> str | None:
    email = claims.get("email")
    if claims.get("email_verified") is not True or not isinstance(email, str):
        return None
    email = email.strip()
    return email if 3 <= len(email) <= 320 and "@" in email else None


def _signing_keys(jwks: dict[str, Any]) -> dict[str, Any]:
    """只取签名公钥。Keycloak 的 JWKS 里还有加密用的 RSA-OAEP 密钥（use=enc），
    PyJWK 无法把它当签名算法加载；整批解析失败会让所有令牌都校验不过。"""
    keys: dict[str, Any] = {}
    for jwk in jwks.get("keys", []):
        if "kid" not in jwk or jwk.get("use", "sig") != "sig":
            continue
        try:
            keys[jwk["kid"]] = jwt.PyJWK(jwk).key
        except jwt.PyJWTError:
            continue  # 不支持的算法：跳过这把，不影响其他签名密钥
    return keys


class JwksCache:
    """按 kid 缓存公钥；遇到未知 kid 时刷新，但两次刷新至少间隔 min_refresh 秒。"""

    def __init__(self, fetch: JwksFetcher, min_refresh: float = 30.0) -> None:
        self._fetch = fetch
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._min_refresh = min_refresh

    async def check_publication(self) -> bool:
        """只检查上游签名键与已加载集合的交集，不替换认证缓存。"""
        published = _signing_keys(await self._fetch())
        return bool(published and (not self._keys or self._keys.keys() & published.keys()))

    async def key_for(self, kid: str) -> Any:
        if kid not in self._keys and time.monotonic() - self._fetched_at >= self._min_refresh:
            jwks = await self._fetch()
            self._keys = _signing_keys(jwks)
            self._fetched_at = time.monotonic()
        if kid not in self._keys:
            raise AuthError("unknown signing key")
        return self._keys[kid]


def http_jwks_fetcher(url: str) -> JwksFetcher:
    async def fetch() -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(url)
            response.raise_for_status()
            data: dict[str, Any] = response.json()
            return data

    return fetch


class TokenVerifier:
    """校验一个 issuer 签发的令牌。trust_roles=False 时忽略令牌中的角色（customer realm）。"""

    def __init__(
        self,
        jwks: JwksCache,
        issuer: str,
        audience: str,
        *,
        trust_roles: bool = True,
        realm: str | None = None,
    ) -> None:
        self._jwks = jwks
        self._issuer = issuer
        self._audience = audience
        self._trust_roles = trust_roles
        # 权限判断按 realm 区分员工与成员，所以由部署显式指定，不依赖 realm 的实际命名
        self._realm = realm or issuer.rstrip("/").rsplit("/", 1)[-1]

    async def check_issuers(self) -> int:
        return int(await self._jwks.check_publication())

    @property
    def issuer(self) -> str:
        return self._issuer

    async def verify(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
            key = await self._jwks.key_for(str(header.get("kid", "")))
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self._audience,
                issuer=self._issuer,
                leeway=30,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthError(str(exc)) from exc
        roles = (
            frozenset((claims.get("realm_access") or {}).get("roles", [])) & PLATFORM_ROLES
            if self._trust_roles
            else frozenset()
        )
        groups = claims.get("groups")
        methods = claims.get("amr")
        sid = claims.get("sid") or claims.get("session_state")
        stable = isinstance(sid, str) and bool(sid)
        handle = json.dumps([self.issuer, claims["sub"], stable, sid if stable else token])
        try:
            expires = datetime.fromtimestamp(int(claims["exp"]), UTC)
        except (ValueError, OverflowError, OSError, TypeError) as exc:
            raise AuthError("invalid expiry") from exc
        return Principal(
            session_id=hashlib.sha256(handle.encode()).hexdigest(),
            expires_at=expires,
            stable=stable,
            recovery=self._realm == "recovery",
            subject=str(claims["sub"]),
            realm=self._realm,
            platform_roles=roles,
            name=claims.get("preferred_username"),
            email=_verified_email(claims),
            groups=tuple(x for x in groups if isinstance(x, str))
            if isinstance(groups, list)
            else (),
            mfa=isinstance(methods, list)
            and ("mfa" in methods or ("pwd" in methods and ("otp" in methods or "hwk" in methods))),
        )


class MultiRealmVerifier:
    """按令牌的 iss 选择对应 realm 的校验器；iss 只用于挑选，签名与声明仍由该校验器完整校验。"""

    def __init__(self, verifiers: list[TokenVerifier]) -> None:
        self._by_issuer = {v.issuer: v for v in verifiers}

    async def check_issuers(self) -> int:
        return sum([await v.check_issuers() for v in self._by_issuer.values()])

    async def verify(self, token: str) -> Principal:
        try:
            issuer = jwt.decode(token, options={"verify_signature": False}).get("iss")
        except jwt.PyJWTError as exc:
            raise AuthError(str(exc)) from exc
        verifier = self._by_issuer.get(str(issuer))
        if verifier is None:
            raise AuthError("untrusted issuer")
        return await verifier.verify(token)


async def verified_session(request: Request) -> Principal:
    """FastAPI 依赖：从 Authorization: Bearer 取出并校验令牌。"""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    verifier: TokenVerifier | MultiRealmVerifier = request.app.state.token_verifier
    try:
        principal = await verifier.verify(token)
        if (
            principal.realm == STAFF_REALM
            and request.app.state.settings.oidc_require_staff_mfa
            and not principal.mfa
        ):
            raise HTTPException(403, "员工登录需要多因素认证")
        from portal_api.sessions import register_session

        return await register_session(request, principal)
    except AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from exc


async def current_principal(request: Request) -> Principal:
    principal = await verified_session(request)
    if principal.recovery:
        from portal_api.sessions import require_grant

        async with request.app.state.sessionmaker() as session:
            await require_grant(session, principal, request.app.state.settings)
    return principal
