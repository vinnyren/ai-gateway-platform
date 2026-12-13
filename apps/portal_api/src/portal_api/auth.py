"""OIDC 认证：校验 Keycloak 签发的 JWT（ADR-0011）。

门户只信任 JWT；从 issuer 推出 realm，从 realm_access.roles 取平台级角色。
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from fastapi import HTTPException, Request, status

PLATFORM_ROLES = frozenset({"platform_admin", "finance", "operations", "auditor", "compliance"})

JwksFetcher = Callable[[], Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class Principal:
    subject: str
    realm: str
    platform_roles: frozenset[str]
    name: str | None = None


class AuthError(Exception):
    pass


class JwksCache:
    """按 kid 缓存公钥；遇到未知 kid 时刷新，但两次刷新至少间隔 min_refresh 秒。"""

    def __init__(self, fetch: JwksFetcher, min_refresh: float = 30.0) -> None:
        self._fetch = fetch
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._min_refresh = min_refresh

    async def key_for(self, kid: str) -> Any:
        if kid not in self._keys and time.monotonic() - self._fetched_at >= self._min_refresh:
            jwks = await self._fetch()
            self._keys = {k["kid"]: jwt.PyJWK(k).key for k in jwks.get("keys", []) if "kid" in k}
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
    def __init__(self, jwks: JwksCache, issuer: str, audience: str) -> None:
        self._jwks = jwks
        self._issuer = issuer
        self._audience = audience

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
        roles = frozenset((claims.get("realm_access") or {}).get("roles", [])) & PLATFORM_ROLES
        return Principal(
            subject=str(claims["sub"]),
            realm=self._issuer.rstrip("/").rsplit("/", 1)[-1],
            platform_roles=roles,
            name=claims.get("preferred_username"),
        )


async def current_principal(request: Request) -> Principal:
    """FastAPI 依赖：从 Authorization: Bearer 取出并校验令牌。"""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    verifier: TokenVerifier = request.app.state.token_verifier
    try:
        return await verifier.verify(token)
    except AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from exc
