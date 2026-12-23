"""测试替身：内存版 LiteLLM Admin API、本地签名的 OIDC 令牌。"""

import json
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from downstream_fake import DownstreamFake

from gw_contracts.litellm_admin import LiteLLMAdmin, hash_key
from gw_contracts.routing import CACHE_STATE, RUNTIME_FIELDS, fingerprint
from portal_api.auth import (
    CUSTOMER_REALM,
    STAFF_REALM,
    JwksCache,
    MultiRealmVerifier,
    TokenVerifier,
)

ISSUER = "http://idp.test/realms/staff"
CUSTOMER_ISSUER = "http://idp.test/realms/customer"
AUDIENCE = "portal"


class FakeLiteLLM:
    def __init__(self) -> None:
        self.downstream = DownstreamFake()
        self.teams: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, dict[str, Any]] = {}  # hash -> key 记录
        # model_info.id -> 部署（model_name、litellm_params、model_info）；语义同 1.113 实测：
        # /model/update 合并 litellm_params，/model/new 遇到已有 id 报 500，不存在的 id 报 400
        self.deployments: dict[str, dict[str, Any]] = {}
        from resource_fake import ResourceFake

        self.resources = ResourceFake()
        self.router_settings: dict[str, Any] = {"enable_pre_call_checks": True}
        self.profiles: dict[str, Any] = {}
        self.routing_runtime: dict[str, Any] = {"semantic_opt_ins": 1}
        self.cache_settings: dict[str, Any] = {}
        self.limit: int | None = None
        self.priority: dict[str, Any] = {}
        self.deployment_calls: list[str] = []
        self.fail_next: dict[str, int] = {}  # path -> 返回的错误码（一次性）
        # 在 /key/generate 返回前执行一次，用于模拟签发期间发生的并发操作
        self.during_generate: Callable[[], Awaitable[None]] | None = None
        # path -> 一次性钩子：在处理该请求前执行
        self.during: dict[str, Callable[[], Awaitable[None]]] = {}
        # path -> 一次性传输层异常：先照常处理请求（模拟「已生效但响应丢失」），再抛出
        self.lose_response: dict[str, Exception] = {}

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/key/generate" and self.during_generate is not None:
            hook, self.during_generate = self.during_generate, None
            await hook()
        if path in self.during:
            await self.during.pop(path)()
        response = self._dispatch(request, path)
        if path in self.lose_response:
            raise self.lose_response.pop(path)
        return response

    def _dispatch(self, request: httpx.Request, path: str) -> httpx.Response:
        if path in self.fail_next:
            return httpx.Response(self.fail_next.pop(path), json={"error": "injected"})
        body = json.loads(request.content) if request.content else {}
        if path.startswith(("/management/v1/customer_", "/customer/")):
            return self.downstream.dispatch(request, body)
        match path:
            case "/router/settings":
                return httpx.Response(
                    200,
                    json={
                        "current_values": self.router_settings,
                        "source": {"enable_pre_call_checks": "config"},
                    },
                )
            case "/config/update":
                self.router_settings.update(body["router_settings"])
                self.limit = body.get("general_settings", {}).get(
                    "global_max_parallel_requests", self.limit
                )
                self.priority = body.get("litellm_settings", {}).get(
                    "priority_reservation_settings", self.priority
                )
                return httpx.Response(200, json={"message": "ok"})
            case "/config/field/delete":
                self.limit = None
                return httpx.Response(200, json={"ok": True})
            case "/cache/settings":
                if request.method == "POST":
                    self.cache_settings = body["cache_settings"]
                return httpx.Response(200, json={"current_values": self.cache_settings})
            case "/cache/settings/test":
                return httpx.Response(200, json={"status": "success"})
            case "/provider/budgets":
                return httpx.Response(
                    200,
                    json={
                        "providers": {
                            k: {**v, "spend": 0.5}
                            for k, v in self.router_settings.get(
                                "provider_budget_config", {}
                            ).items()
                        }
                    },
                )
            case "/gw/routing/runtime":
                router = self.router_settings
                checks = router.get("optional_pre_call_checks", [])
                return httpx.Response(
                    200,
                    json={
                        "fields": {k: fingerprint(router.get(k)) for k in RUNTIME_FIELDS},
                        "preflight": router["enable_pre_call_checks"],
                        "session_affinity": "session_affinity" in checks,
                        "enforce_limits": "enforce_model_rate_limits" in checks,
                        "budget_active": bool(router.get("provider_budget_config")),
                        "cache_enabled": bool(self.cache_settings.get("supported_call_types")),
                        "cache_profiles": self.profiles,
                        "cache": fingerprint({k: self.cache_settings.get(k) for k in CACHE_STATE}),
                        "cooldowns": [],
                        "redis_ready": True,
                        "global_limit": self.limit,
                        "in_flight": 0 if self.limit else None,
                        "dynamic_source": "db" if self.priority else "unset",
                        "dynamic_settings": fingerprint(self.priority),
                        "dynamic_loaded": True,
                        "cache_type": self.cache_settings.get("type"),
                        "cache_ttl": self.cache_settings.get("ttl"),
                        "cache_isolated": bool(self.cache_settings),
                        **self.routing_runtime,
                    },
                )
            case "/health/liveliness":
                return httpx.Response(200, json={"status": "ok"})
            case "/team/info":
                team_id = request.url.params["team_id"]
                if team_id not in self.teams:
                    return httpx.Response(404, json={"detail": "not found"})
                return httpx.Response(
                    200, json={"team_id": team_id, "team_info": self.teams[team_id]}
                )
            case "/team/new":
                if body["team_id"] in self.teams:
                    return httpx.Response(400, json={"detail": "exists"})
                self.teams[body["team_id"]] = body
                return httpx.Response(200, json=body)
            case "/team/update":
                self.teams[body["team_id"]].update(body)
                return httpx.Response(200, json=body)
            case "/team/list":
                return httpx.Response(
                    200, json=[{"team_id": t, **v} for t, v in self.teams.items()]
                )
            case "/model/info":
                wanted = request.url.params.get("litellm_model_id")
                if wanted is None:
                    return httpx.Response(200, json={"data": list(self.deployments.values())})
                if wanted not in self.deployments:
                    return httpx.Response(400, json={"detail": f"Model id = {wanted} not found"})
                return httpx.Response(200, json={"data": [self.deployments[wanted]]})
            case "/model/new":
                self.deployment_calls.append(path)
                model_id = body["model_info"]["id"]
                if model_id in self.deployments:
                    return httpx.Response(500, json={"error": "Failed to add model to db"})
                self.deployments[model_id] = body
                return httpx.Response(200, json=body)
            case "/model/update":
                self.deployment_calls.append(path)
                model_id = body["model_info"]["id"]
                if model_id not in self.deployments:
                    return httpx.Response(500, json={"error": "model not found"})
                current = self.deployments[model_id]
                merged = {k: v for k, v in body["litellm_params"].items() if v is not None}
                current["litellm_params"] = current["litellm_params"] | merged
                current["model_info"] = current["model_info"] | body["model_info"]
                current["model_name"] = body["model_name"]
                return httpx.Response(200, json=current)
            case "/model/delete":
                self.deployment_calls.append(path)
                if self.deployments.pop(body["id"], None) is None:
                    return httpx.Response(
                        400, json={"error": f"Model with id={body['id']} not found in db"}
                    )
                return httpx.Response(200, json={"message": "deleted"})
            case "/team/block" | "/team/unblock":
                if body["team_id"] not in self.teams:
                    return httpx.Response(404, json={"detail": "team not found"})
                self.teams[body["team_id"]]["blocked"] = path == "/team/block"
                return httpx.Response(200, json=self.teams[body["team_id"]])
            case "/key/generate" | "/key/service-account/generate":
                if body["team_id"] not in self.teams:
                    return httpx.Response(400, json={"detail": "team not found"})
                plaintext = "sk-" + secrets.token_urlsafe(16)
                key_hash = hash_key(plaintext)
                self.keys[key_hash] = body | {"token": key_hash}
                if body.get("duration"):  # 与 LiteLLM 一致：expires = 现在 + duration（秒）
                    seconds = int(str(body["duration"]).removesuffix("s"))
                    expires = datetime.now(UTC) + timedelta(seconds=seconds)
                    self.keys[key_hash]["expires"] = expires.isoformat()
                return httpx.Response(200, json={"key": plaintext, "token_id": key_hash})
            case "/key/update":
                if body["key"] not in self.keys:
                    return httpx.Response(404, json={"detail": "key not found"})
                if body.get("duration"):
                    seconds = int(body["duration"].removesuffix("s"))
                    body["expires"] = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()
                self.keys[body["key"]].update({k: v for k, v in body.items() if k != "key"})
                return httpx.Response(200, json=self.keys[body["key"]])
            case "/spend/logs":
                call = request.url.params.get("request_id", "")
                if not call.startswith("demo-"):
                    return httpx.Response(200, json=[])
                identity = call[5:]
                meta = {
                    "user_api_key_customer_" + k + "_id": identity
                    for k in ("org", "team", "member")
                }
                if identity.startswith("legacy-"):
                    meta = {}
                return httpx.Response(
                    200,
                    json=[
                        dict(
                            request_id=call,
                            metadata=meta,
                            end_user=identity,
                            model_group="aurora-chat",
                            spend=0.0032,
                            total_tokens=800,
                            request_duration_ms=328,
                            status="success",
                            messages="redact-me",
                        )
                    ],
                )
            case "/key/list":
                alias = request.url.params.get("key_alias")
                found = [k for k in self.keys.values() if k["key_alias"] == alias]
                return httpx.Response(200, json={"keys": found})
            case "/key/delete":
                missing = [h for h in body["keys"] if h not in self.keys]
                if missing:
                    return httpx.Response(404, json={"detail": "not found"})
                for h in body["keys"]:
                    del self.keys[h]
                return httpx.Response(200, json={"deleted_keys": body["keys"]})
        return self.resources.handle(request, body) or httpx.Response(
            404, json={"detail": f"unhandled {path}"}
        )

    def admin(self) -> LiteLLMAdmin:
        return LiteLLMAdmin(
            httpx.AsyncClient(
                base_url="http://litellm.test", transport=httpx.MockTransport(self._handle)
            )
        )


class FakeIdP:
    def __init__(self) -> None:
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = uuid.uuid4().hex
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key()))
        # 与 Keycloak 一样，JWKS 里除签名密钥外还有一把加密用的 RSA-OAEP 密钥（use=enc）
        enc_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
        enc = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(enc_key))
        self.jwks = {
            "keys": [
                enc | {"kid": uuid.uuid4().hex, "alg": "RSA-OAEP", "use": "enc"},
                jwk | {"kid": self.kid, "alg": "RS256", "use": "sig"},
            ]
        }

    def verifier(self) -> MultiRealmVerifier:
        """staff 与 customer 两个 realm，用同一把测试签名密钥。"""

        async def fetch() -> dict[str, Any]:
            return self.jwks

        return MultiRealmVerifier(
            [
                TokenVerifier(
                    JwksCache(fetch, min_refresh=0),
                    issuer=ISSUER,
                    audience=AUDIENCE,
                    realm=STAFF_REALM,
                ),
                TokenVerifier(
                    JwksCache(fetch, min_refresh=0),
                    issuer=CUSTOMER_ISSUER,
                    audience=AUDIENCE,
                    trust_roles=False,
                    realm=CUSTOMER_REALM,
                ),
            ]
        )

    def token(self, sub: str, roles: list[str] | None = None, **overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "sub": sub,
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + 300,
            "realm_access": {"roles": roles or []},
        } | overrides
        return jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": self.kid})

    def headers(self, sub: str, roles: list[str] | None = None, **overrides: Any) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token(sub, roles, **overrides)}"}

    def customer_headers(self, sub: str, **overrides: Any) -> dict[str, str]:
        """customer realm 的令牌（成员）。"""
        return self.headers(sub, iss=CUSTOMER_ISSUER, **overrides)


async def sign_checklist(
    client: httpx.AsyncClient, headers: dict[str, str], retention_months: int = 6
) -> None:
    """合规签齐确认单（开户开关的前提）。"""
    from portal_api.compliance import ITEMS

    for item in ITEMS:
        r = await client.put(
            f"/api/v1/compliance/checklist/{item.key}",
            json={
                "reference": f"REF-{item.key}",
                "value": retention_months if item.numeric else None,
                "note": "测试签字",
            },
            headers=headers,
        )
        assert r.status_code == 200, r.text
