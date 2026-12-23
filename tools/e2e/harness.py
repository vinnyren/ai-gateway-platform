"""前端端到端测试台（上线准备 R-3）：一个源站上跑真实的门户后端、前端构建产物与最小 OIDC。

真实的部分：portal_api（全部路由与中间件）、PostgreSQL（每次新建库并迁移到 head）、Valkey、
ClickHouse，以及子进程里的 ``python -m portal_worker run``（价目快照与余额下发、结算、用量入库）。

替身都在外部系统边界上：
- 对象存储：回单与加密内容只保留在进程内，支付与短信仅使用沙箱和内存渠道。
- OIDC：/idp/realms/{staff,customer} 下的授权码＋PKCE 提供方，登录页只要求输入用户名。
  员工用户名决定平台角色（见 STAFF_ROLES）；客户 realm 不带角色，与 Keycloak 部署一致。
- 持久模式：使用实际 LiteLLM 管理、调用与计费，不挂载测试夹具，缺少代理配置时拒绝启动。
- 仅临时回归使用门户测试共用的内存替身 FakeLiteLLM（team 与 key 记录）。网关一侧的调用由
  ``POST /e2e/call`` 代替：用真实的 gateway_ext 预扣（Reserver）与结算事件构建
  （build_usage_event），把事件写进真实的用量流，由 worker 结算。

只给本地与 CI 用：令牌签名密钥每次启动随机生成，进程退出即作废。

用法（先 ``pnpm build``）::

    E2E_ADMIN_URL=postgresql://postgres:pw@localhost:5432/postgres \\
    uv run python tools/e2e/harness.py --port 8790
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import html
import json
import logging
import os
import re
import secrets
import signal
import sys
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import asyncpg
import jwt
import redis.asyncio as redis
import uvicorn
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from litellm.proxy._types import ProxyException
from pydantic import BaseModel, SecretStr
from redis.exceptions import TimeoutError as RedisTimeout

ROOT = Path(__file__).resolve().parents[2]
DISPOSABLE_PARENT = Path("/tmp").resolve()
sys.path.insert(0, str(ROOT / "apps" / "portal_api" / "tests"))

from customer_fixtures import mount_customer_fixtures  # noqa: E402
from demo_catalog import mount_catalog_fixture  # noqa: E402
from portal_fakes import FakeLiteLLM  # noqa: E402
from release_upstream import mount_release_upstream  # noqa: E402
from sqlalchemy import text  # noqa: E402
from staff_fixtures import MemoryObjects, mount_staff_fixtures  # noqa: E402

from gateway_ext import agent_bridge, batches, source_ip  # noqa: E402
from gateway_ext.billing import Reserver  # noqa: E402
from gateway_ext.publisher import UsagePublisher  # noqa: E402
from gateway_ext.usage import build_usage_event  # noqa: E402
from gw_contracts.clickhouse import ClickHouse  # noqa: E402
from gw_contracts.downstream import READY_KEY  # noqa: E402
from gw_contracts.litellm_admin import hash_key  # noqa: E402
from portal_api.auth import (  # noqa: E402
    CUSTOMER_REALM,
    STAFF_REALM,
    JwksCache,
    MultiRealmVerifier,
    TokenVerifier,
)
from portal_api.main import create_app  # noqa: E402
from portal_api.settings import Settings  # noqa: E402

logger = logging.getLogger("e2e")

AUDIENCE = "portal"
CLIENT_ID = "portal-web"
# 员工用户名 → 平台角色。规格里用 ops 开户；其余供种子数据（合规签字、价目审批）使用
STAFF_ROLES: dict[str, list[str]] = {
    "ops": ["operations"],
    "finance": ["finance"],
    "compliance": ["compliance"],
    "admin": ["platform_admin"],
    "admin2": ["platform_admin"],
    "auditor": ["auditor"],
    "reviewer": ["compliance"],
}
MODEL = "e2e-chat"


class IdP:
    """最小授权码＋PKCE 提供方。授权码一次性、60 秒有效；不发刷新令牌。"""

    def __init__(self, base_url: str, *, demo: bool = False) -> None:
        self.demo = demo
        self.base_url = base_url.rstrip("/")
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = uuid.uuid4().hex
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self._key.public_key()))
        self.jwks = {"keys": [public | {"kid": self.kid, "alg": "RS256", "use": "sig"}]}
        self._codes: dict[str, dict[str, Any]] = {}

    def issuer(self, realm: str) -> str:
        return f"{self.base_url}/idp/realms/{realm}"

    def verifier(self) -> MultiRealmVerifier:
        async def fetch() -> dict[str, Any]:
            return self.jwks

        return MultiRealmVerifier(
            [
                TokenVerifier(
                    JwksCache(fetch, min_refresh=0),
                    issuer=self.issuer("staff"),
                    audience=AUDIENCE,
                    realm=STAFF_REALM,
                ),
                *(
                    [
                        TokenVerifier(
                            JwksCache(fetch, min_refresh=0),
                            issuer=self.issuer("recovery"),
                            audience=AUDIENCE,
                            realm="recovery",
                        )
                    ]
                    if os.getenv("E2E_RECOVERY") == "1"
                    else []
                ),
                TokenVerifier(
                    JwksCache(fetch, min_refresh=0),
                    issuer=self.issuer("customer"),
                    audience=AUDIENCE,
                    trust_roles=False,
                    realm=CUSTOMER_REALM,
                ),
            ]
        )

    def _sign(self, claims: dict[str, Any]) -> str:
        return jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": self.kid})

    def access_token(self, realm: str, username: str, ttl: int = 3600) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "sub": _subject(realm, username),
            "iss": self.issuer(realm),
            "aud": AUDIENCE,
            "azp": CLIENT_ID,
            "iat": now,
            "exp": now + ttl,
            "preferred_username": username,
            "email": f"{username}@e2e.invalid",
            # 模拟 customer realm 已验证邮箱（门户同步到成员，管理员收通知邮件）
            "email_verified": True,
        }
        if realm == "recovery" and os.getenv("E2E_RECOVERY") == "1":
            claims.update(amr=["mfa"], sid=uuid.uuid4().hex)
        if realm in {"staff", "recovery"}:
            claims["realm_access"] = {"roles": STAFF_ROLES.get(username, [])}
        return self._sign(claims)

    def headers(self, realm: str, username: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token(realm, username)}"}

    def mount(self, app: FastAPI) -> None:
        prefix = "/idp/realms/{realm}"

        @app.get(prefix + "/.well-known/openid-configuration", include_in_schema=False)
        async def discovery(realm: str) -> dict[str, Any]:
            iss = self.issuer(_realm(realm))
            oidc = f"{iss}/protocol/openid-connect"
            return {
                "issuer": iss,
                "authorization_endpoint": f"{oidc}/auth",
                "token_endpoint": f"{oidc}/token",
                "jwks_uri": f"{oidc}/certs",
                "end_session_endpoint": f"{oidc}/logout",
                "response_types_supported": ["code"],
                "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256"],
                "code_challenge_methods_supported": ["S256"],
                "grant_types_supported": ["authorization_code"],
            }

        @app.get(prefix + "/protocol/openid-connect/certs", include_in_schema=False)
        async def certs(realm: str) -> dict[str, Any]:
            _realm(realm)
            return self.jwks

        @app.get(prefix + "/protocol/openid-connect/auth", include_in_schema=False)
        async def authorize_form(realm: str, request: Request) -> HTMLResponse:
            _realm(realm)
            params = dict(request.query_params)
            pkce = params.get("code_challenge_method") == "S256"
            if params.get("response_type") != "code" or not pkce:
                raise HTTPException(400, "only authorization code + PKCE S256")
            hidden = "".join(
                f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                for k, v in params.items()
            )
            if self.demo:
                from demo_site import login

                return login(realm == "staff", hidden)
            title = "员工登录" if realm == "staff" else "客户登录 / 注册"
            return HTMLResponse(
                f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>{title}（测试身份提供方）</title></head><body>
<h1>{title}</h1><form method="post">{hidden}
<label>用户名 <input name="username" autocomplete="off" required></label>
<button type="submit">登录</button></form></body></html>"""
            )

        @app.post(prefix + "/protocol/openid-connect/auth", include_in_schema=False)
        async def authorize(realm: str, request: Request) -> RedirectResponse:
            form = _form(await request.body())
            username = form.get("username", "").strip()
            redirect_uri = form.get("redirect_uri", "")
            if not username or form.get("client_id") != CLIENT_ID:
                raise HTTPException(400, "username and client_id are required")
            if urlsplit(redirect_uri).netloc != urlsplit(self.base_url).netloc:
                raise HTTPException(400, "redirect_uri must be on this origin")
            code = secrets.token_urlsafe(24)
            self._codes[code] = {
                "realm": _realm(realm),
                "username": username,
                "redirect_uri": redirect_uri,
                "challenge": form.get("code_challenge", ""),
                "nonce": form.get("nonce"),
                "expires": time.monotonic() + 60,
            }
            query = urlencode({"code": code, "state": form.get("state", "")})
            return RedirectResponse(f"{redirect_uri}?{query}", status_code=302)

        @app.post(prefix + "/protocol/openid-connect/token", include_in_schema=False)
        async def token(realm: str, request: Request) -> JSONResponse:
            form = _form(await request.body())
            grant = self._codes.pop(form.get("code", ""), None)
            if (
                form.get("grant_type") != "authorization_code"
                or grant is None
                or grant["realm"] != _realm(realm)
                or grant["expires"] < time.monotonic()
                or grant["redirect_uri"] != form.get("redirect_uri")
                or _challenge(form.get("code_verifier", "")) != grant["challenge"]
            ):
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            now = int(time.time())
            id_claims: dict[str, Any] = {
                "sub": _subject(grant["realm"], grant["username"]),
                "iss": self.issuer(grant["realm"]),
                "aud": CLIENT_ID,
                "iat": now,
                "exp": now + 3600,
                "preferred_username": grant["username"],
                "name": grant["username"],
            }
            if grant["nonce"]:
                id_claims["nonce"] = grant["nonce"]
            return JSONResponse(
                {
                    "access_token": self.access_token(grant["realm"], grant["username"]),
                    "id_token": self._sign(id_claims),
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "scope": "openid profile email",
                },
                headers={"Cache-Control": "no-store"},
            )

        @app.get(prefix + "/protocol/openid-connect/logout", include_in_schema=False)
        async def logout(realm: str, request: Request) -> RedirectResponse:
            _realm(realm)
            target = request.query_params.get("post_logout_redirect_uri") or self.base_url + "/"
            if urlsplit(target).netloc != urlsplit(self.base_url).netloc:
                target = self.base_url + "/"
            return RedirectResponse(target, status_code=302)


def _realm(realm: str) -> str:
    if realm == "recovery" and os.getenv("E2E_RECOVERY") == "1":
        return realm
    if realm not in ("staff", "customer"):
        raise HTTPException(404, "unknown realm")
    return realm


def _subject(realm: str, username: str) -> str:
    # 同一用户名在两个 realm 是两个账号，与 Keycloak 一致
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"e2e:{realm}:{username}"))


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _form(body: bytes) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(body.decode(), keep_blank_values=True).items()}


class _Server(uvicorn.Server):
    """uvicorn 收到信号后会在 serve() 返回前重新抛出该信号，进程就此退出，清理代码来不及执行
    （worker 子进程成了孤儿、测试库没删）。这里改由测试台自己接信号，让 serve() 正常返回。"""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield

    def request_exit(self) -> None:
        self.should_exit = True


class CallIn(BaseModel):
    api_key: str
    model: str = MODEL
    prompt: str = "你好"
    prompt_tokens: int = 1200
    completion_tokens: int = 300


def mount_gateway(
    app: FastAPI, litellm: FakeLiteLLM, valkey: redis.Redis, *, fixtures: bool = True
) -> None:
    """``POST /e2e/call``：模拟一次经网关的调用（LiteLLM 鉴权 → 预扣 → 上游 → 结算事件）。"""
    reserver = Reserver(valkey, refresh_s=0)
    publisher = UsagePublisher(valkey, min_replicas=0)

    app.include_router(batches.endpoints(valkey))
    app.include_router(agent_bridge.endpoints())

    async def published() -> set[str]:
        from gw_domain.price_book import DEFAULT_TIER
        from portal_api import catalog

        async with app.state.sessionmaker() as db:
            board = await catalog.marketplace(db, DEFAULT_TIER)
            return {model.model for model in board.models}

    @app.get("/v1/models", include_in_schema=False)
    async def batch_models(request: Request) -> JSONResponse:
        key = request.headers.get("authorization", "").removeprefix("Bearer ")
        if hash_key(key) not in litellm.keys:
            return _error(401, "invalid_api_key", "令牌无效或已吊销")
        data = [{"id": model} for model in sorted(await published())]
        return JSONResponse({"object": "list", "data": data, "simulated": True})

    @app.post("/v1/chat/completions", include_in_schema=False)
    async def batch_chat(request: Request) -> Response:
        try:
            payload = await request.json()
            model = payload["model"]
            messages = payload["messages"]
            if (
                not isinstance(model, str)
                or not model.strip()
                or not isinstance(messages, list)
                or not messages
                or not isinstance(messages[0]["content"], str)
            ):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            return _error(400, "invalid_request", "请提供模型和文本消息")
        if getattr(app.state, "personal_lock", None) is not None:
            from sqlalchemy import select

            from portal_api.models import Channel

            async with app.state.sessionmaker() as db:
                private = await db.scalar(
                    select(Channel.id).where(
                        Channel.personal_connection_id.is_not(None),
                        (Channel.upstream_model == model) | (Channel.name == model),
                    )
                )
                if model.startswith(("exp/", "probe/")) or private:
                    return _error(403, "internal_only", "个人套餐不能通过公开接口使用")
        if not fixtures:
            if (
                hash_key(request.headers.get("authorization", "").removeprefix("Bearer "))
                not in litellm.keys
            ):
                return _error(401, "invalid_api_key", "令牌无效或已吊销")
            if model not in await published():
                return _error(404, "model_not_found", "未找到已上架的公开模型")
            from sqlalchemy import select

            from portal_api.models import Channel, ChannelStatus

            async with app.state.sessionmaker() as db:
                urls = list(
                    await db.scalars(
                        select(Channel.base_url).where(
                            Channel.model == model, Channel.status == ChannelStatus.ACTIVE
                        )
                    )
                )
            if not urls or not all(
                u and (urlsplit(u).hostname or "").endswith(".invalid") for u in urls
            ):
                return _error(
                    503, "gateway_not_connected", "该渠道需连接真实推理网关，未模拟调用或计费"
                )
        await asyncio.sleep(0.15)
        result = await call(
            CallIn(
                api_key=request.headers.get("authorization", "").removeprefix("Bearer "),
                model=payload["model"],
                prompt=payload["messages"][0]["content"],
                prompt_tokens=8,
                completion_tokens=2,
            ),
            request,
        )
        if result.status_code != 200:
            return result
        reply = json.loads(bytes(result.body))
        headers = {"x-request-id": reply["id"], "x-gateway-simulated": "true"}
        reply["simulated"] = True
        if not fixtures:
            reply["choices"][0]["message"]["content"] = "本地模拟响应，未请求模型服务。"
        if payload.get("stream") is True:
            data = {"id": reply["id"], "model": model, "object": "chat.completion.chunk"}
            chunks = [
                data | {"choices": [{"index": 0, "delta": reply["choices"][0]["message"]}]},
                data | {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                data | {"choices": [], "usage": reply["usage"]},
            ]
            stream = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
            return Response(
                stream + "data: [DONE]\n\n", media_type="text/event-stream", headers=headers
            )
        return JSONResponse(reply, headers=headers)

    async def call(body: CallIn, request: Request) -> JSONResponse:
        key = litellm.keys.get(hash_key(body.api_key))
        if key is None:
            return _error(401, "invalid_api_key", "令牌无效或已吊销")
        expires = key.get("expires")  # 与 LiteLLM 一致：过期的 key 鉴权即 401
        if expires and datetime.fromisoformat(str(expires)) <= datetime.now(UTC):
            return _error(401, "expired_key", "令牌已过期")
        team = litellm.teams.get(str(key.get("team_id")), {})
        auth = SimpleNamespace(
            metadata=key.get("metadata") or {}, team_metadata=team.get("metadata") or {}
        )
        call_id = str(uuid.uuid4())
        data: dict[str, Any] = {
            "model": body.model,
            "messages": [{"role": "user", "content": body.prompt}],
            "max_tokens": body.completion_tokens,
            "litellm_call_id": call_id,
            # 与 LiteLLM 一致：直连对端写进 metadata，请求头放在 proxy_server_request
            "metadata": {"requester_ip_address": request.client.host if request.client else ""},
            "proxy_server_request": {"headers": dict(request.headers)},
        }
        try:
            source_ip.check(auth, data, hops=0)  # 测试台前面没有代理
            await reserver.reserve(auth, data)
        except ProxyException as exc:
            return _error(int(exc.code or 500), str(exc.type), str(exc.message))
        usage = {"prompt_tokens": body.prompt_tokens, "completion_tokens": body.completion_tokens}
        event = build_usage_event(
            {
                "litellm_call_id": call_id,
                "litellm_params": {"metadata": data["metadata"]},
                "standard_logging_object": {
                    "id": call_id,
                    "model_group": body.model,
                    "model_id": "e2e-upstream",
                    "status": "success",
                    "endTime": time.time(),
                    "metadata": {
                        "user_api_key_auth_metadata": auth.metadata,
                        "usage_object": usage,
                    },
                },
            }
        )
        if event is None or not await publisher.publish(event):
            return _error(500, "e2e_publish_failed", "结算事件写入失败")
        trace = dict(
            principal_kind=event.principal_kind.value,
            principal_id=event.principal_id,
            request_id=str(uuid.uuid4()),
            call_id=call_id,
            model=event.model,
            target_model=event.model,
            channel_id=event.channel_id,
            occurred_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            sequence=2,
            succeeded=True,
            duration_ms=82,
            upstream_version="test-1",
        )
        await request.app.state.clickhouse.insert(
            "request_trace",
            [
                trace
                | dict(
                    kind="attempt",
                    attempt_id="1",
                    stage="upstream",
                    sequence=1,
                    channel_id="primary-test",
                    succeeded=False,
                    error_code="429",
                ),
                trace | dict(kind="attempt", attempt_id="2", stage="fallback"),
                trace | dict(kind="request", stage="complete"),
            ],
        )
        return JSONResponse(
            {
                "id": call_id,
                "object": "chat.completion",
                "model": body.model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "你好！"}}],
                "usage": usage | {"total_tokens": sum(usage.values())},
            }
        )

    if fixtures:
        app.post("/e2e/call", include_in_schema=False)(call)


def _error(code: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"type": kind, "message": message}}, status_code=code)


def mount_spa(app: FastAPI, dist: Path) -> None:
    """构建产物；不带扩展名的路径回落到 index.html（前端路由），找不到的静态文件 404。"""
    index = dist / "index.html"
    if not index.is_file():
        raise SystemExit(f"{index} not found: run `pnpm build` in apps/portal_web first")
    root = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        target = (root / path).resolve()
        if target.is_file() and target.is_relative_to(root):
            return FileResponse(target)
        if "." in path.rsplit("/", 1)[-1]:
            return Response(status_code=404)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


async def seed(app: FastAPI, idp: IdP) -> None:
    """平台侧前提：合规签齐确认单并打开开户开关、发布价目表、模型上架（都走真实接口）。"""
    import httpx

    from portal_api.compliance import ITEMS

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://e2e") as client:

        async def ok(r: httpx.Response) -> dict[str, Any]:
            if r.status_code >= 300:
                where = f"{r.request.method} {r.request.url}"
                raise RuntimeError(f"seed {where}: {r.status_code} {r.text}")
            return dict(r.json()) if r.content else {}

        compliance = idp.headers("staff", "compliance")
        for item in ITEMS:
            await ok(
                await client.put(
                    f"/api/v1/compliance/checklist/{item.key}",
                    json={
                        "reference": f"E2E-{item.key}",
                        "value": 6 if item.numeric else None,
                        "note": "端到端测试签字",
                    },
                    headers=compliance,
                )
            )
        await ok(
            await client.put(
                "/api/v1/onboarding",
                json={"enabled": True, "note": "端到端测试"},
                headers=compliance,
            )
        )
        rule = {"currency": "CNY", "input": 2_000_000, "output": 8_000_000}
        request = await ok(
            await client.post(
                "/api/v1/price-books/publish-requests",
                json={
                    "content": {
                        "fx_rates": {},
                        "tiers": {"standard": 1_000_000, "staff_test": 900_000},
                        "models": {MODEL: {"base_cost": rule, "ratio_ppm": 1_500_000}},
                        "channels": {},
                        "exclusive": {},
                    },
                    "reason": "端到端测试价目",
                },
                headers=idp.headers("staff", "ops"),
            )
        )
        await ok(
            await client.post(
                f"/api/v1/approvals/{request['id']}/approve",
                json={},
                headers=idp.headers("staff", "finance"),
            )
        )
        await ok(
            await client.put(
                f"/api/v1/model-listings/{MODEL}",
                json={
                    "display_name": "E2E Chat",
                    "vendor": "测试",
                    "description": "端到端测试用模型",
                    "context_tokens": 32000,
                    "capabilities": ["chat"],
                    "sort_order": 0,
                },
                headers=idp.headers("staff", "ops"),
            )
        )


@contextlib.asynccontextmanager
async def database(admin_url: str, store: str = "") -> AsyncIterator[str]:
    name = f"portal_e2e_{store or uuid.uuid4().hex[:8]}"
    conn = await asyncpg.connect(admin_url)
    try:
        if not store or not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname=$1", name):
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    base = admin_url.rsplit("/", 1)[0].replace("postgresql://", "postgresql+asyncpg://", 1)
    url = f"{base}/{name}"
    try:
        cfg = Config(str(ROOT / "apps" / "portal_api" / "alembic.ini"))
        cfg.attributes["database_url"] = url
        await asyncio.to_thread(command.upgrade, cfg, "head")
        yield url
    finally:
        if not store:
            conn = await asyncpg.connect(admin_url)
            try:
                await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            finally:
                await conn.close()


def worker_env(
    database_url: str, valkey_url: str, clickhouse_url: str, ch_db: str
) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKER_")}
    env.pop("GW_METRICS_PORT", None)
    return env | {
        "WORKER_DATABASE_URL": database_url,
        "WORKER_VALKEY_URL": valkey_url,
        "WORKER_CLICKHOUSE_URL": clickhouse_url,
        "WORKER_CLICKHOUSE_DATABASE": ch_db,
        "WORKER_CONTENT_ARCHIVE": "false",
        "WORKER_CONSUMER_NAME": "e2e",
        "WORKER_BLOCK_MS": "200",
        "WORKER_PRICE_SYNC_INTERVAL_S": "1",
        "WORKER_BALANCE_SYNC_INTERVAL_S": "1",
        "WORKER_HOLD_SWEEP_INTERVAL_S": "5",
    }


def archive_options(root: Path | None, store: str) -> dict[str, str]:
    """本机 S3 由安装环境提供，账号、授权和采样仍由工作台管理。"""
    if not root:
        return {}
    config = os.environ.get("E2E_ARCHIVE_CONFIG")
    endpoint = os.environ.get("E2E_ARCHIVE_URL", "")
    if config and os.environ.get("E2E_ARCHIVE_PORT"):
        endpoint = "http://127.0.0.1:" + os.environ["E2E_ARCHIVE_PORT"]
    if not endpoint:
        return {}
    url = endpoint
    if not re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]{4,5}", url) or not urlsplit(url).port:
        raise ValueError("本机归档只接收本机对象存储地址")
    if config:
        path = Path(config)
        if path.is_symlink() or path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid():
            raise PermissionError("本机归档凭据文件必须私有")
        auth = json.loads(path.read_text())["identities"][0]["credentials"][0]
        access, secret = auth["accessKey"], auth["secretKey"]
    else:
        access = os.environ["E2E_ARCHIVE_ACCESS"]
        secret = os.environ["E2E_ARCHIVE_SECRET"]
    if not access or not secret:
        raise ValueError("未提供归档存储访问凭据")
    if (root / "archive-enabled").exists() and not (root / "content.key").is_file():
        raise RuntimeError("缺少归档密钥，请恢复原密钥")
    kek = base64.b64encode(local_secret(root, "content.key")).decode()
    (root / "archive-enabled").touch(mode=0o600)
    return dict(
        s3_endpoint=url,
        s3_access_key=access,
        s3_secret_key=secret,
        s3_bucket="archive-" + store,
        content_kek="local:" + kek,
        content_transit_url=os.getenv("E2E_TRANSIT_URL", ""),
        content_transit_token_file=os.getenv("E2E_TRANSIT_TOKEN_FILE", ""),
        content_transit_ca=os.getenv("E2E_TRANSIT_CA", ""),
    )


def local_secret(root: Path | None, filename: str) -> bytes:
    if not root:
        return secrets.token_bytes(32)
    location = root / filename
    if not location.exists():
        if filename == "encryption.key" and (root / "initialized").exists():
            raise RuntimeError("缺少原演示密钥，请恢复备份")
        with location.open("xb") as fp:
            location.chmod(0o600)
            fp.write(secrets.token_bytes(32))
    if location.is_symlink() or location.stat().st_mode & 0o077:
        raise PermissionError("本机密钥必须为私有文件")
    value = location.read_bytes()
    if len(value) != 32:
        raise RuntimeError("本机密钥损坏")
    return value


def storage_id(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode()).hexdigest()


async def prepare_cache(valkey: redis.Redis, root: Path | None) -> None:
    """只清空隔离回归库。持久实例包含受理中的预扣和幂等记录，不能清理。"""
    owner_key = "gw:harness:durable-owner"
    if root is not None:
        owner = storage_id(root).encode()
        if not await valkey.set(owner_key, owner, nx=True) and await valkey.get(owner_key) != owner:
            raise RuntimeError("此 Valkey 库已绑定其他持久实例，请分配独立库")
        return
    # WATCH 防止检查和清理之间另一实例新建持久标记。冲突时终止，避免误清。

    for attempt in range(3):
        try:
            async with valkey.pipeline() as pipe:
                await pipe.watch(owner_key)
                if await pipe.exists(owner_key):
                    raise RuntimeError("拒绝重置持久实例的 Valkey 库，请更换测试库")
                pipe.multi()  # type: ignore[no-untyped-call]  # redis-py 的 MULTI 缺少返回标注
                pipe.flushdb(asynchronous=True)
                await pipe.execute()
            return
        except (RedisTimeout, redis.ConnectionError):
            if attempt == 2:
                raise
            await asyncio.sleep(0.5 * (attempt + 1))


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=int(os.environ.get("E2E_PORT", "8790")))
    parser.add_argument("--dist", type=Path, default=ROOT / "apps" / "portal_web" / "dist")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("casbin").setLevel(logging.WARNING)  # 每次鉴权一行，淹没其余日志

    admin_url = os.environ.get("E2E_ADMIN_URL", "postgresql://postgres@localhost:5432/postgres")
    valkey_url = os.environ.get("E2E_VALKEY_URL", "redis://localhost:6379/7")
    clickhouse_url = os.environ.get("E2E_CLICKHOUSE_URL", "http://localhost:8123")
    # Opt-in durable demo databases. The installer supplies only service configuration,
    # never model IDs, credentials, employee grants, prices or routes.
    folder = os.getenv("E2E_DATA_DIR")
    root = Path(folder) if folder else None
    empty = os.getenv("E2E_EMPTY") == "1"
    store = ""
    kek = secrets.token_bytes(32)
    proxy: tuple[str, str] | None = None
    if root:
        import demo_gateway

        proxy = demo_gateway.credentials(
            os.getenv("E2E_LITELLM_URL", ""), Path(os.getenv("E2E_LITELLM_FILE", ""))
        )
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
            raise PermissionError("演示数据库目录须为当前用户私有")
        kek = local_secret(root, "encryption.key")
        store = storage_id(root)[:12]
    if override := os.getenv("E2E_CLOSE_AS_OF"):
        from portal_api import billing_clock

        # No HTTP clock control. The opt-in must be bound to a disposable local installation.
        if (
            not root
            or not root.resolve().is_relative_to(DISPOSABLE_PARENT)
            or args.port in {8890, 8791}
            or not proxy
            or os.getenv("E2E_DISPOSABLE_STORE") != store
            or any(
                urlsplit(v).hostname not in {"127.0.0.1", "localhost"}
                for v in (admin_url, valkey_url, clickhouse_url)
            )
        ):
            raise SystemExit("账期时钟只能用于明确绑定的本机隔离库")
        fixed = datetime.fromisoformat(override)
        if fixed.tzinfo is None:
            raise SystemExit("必须指定账期时区")
        billing_clock.as_of.set(fixed.astimezone(UTC))
    ch_db = f"e2e_{store or uuid.uuid4().hex[:8]}"
    base_url = f"http://localhost:{args.port}"

    valkey = redis.from_url(valkey_url)
    await prepare_cache(valkey, root)
    from local_services import DiskVouchers, supervise

    merchant_secret = local_secret(root, "sandbox.key").hex()
    async with (
        database(admin_url, store) as database_url,
        supervise(root, database_url, args.port, merchant_secret) as local,
    ):
        env = worker_env(database_url, valkey_url, clickhouse_url, ch_db)
        if root:
            # Keep the department dashboard current on a single local worker.
            env["WORKER_ROLLUP_INTERVAL_S"] = "8"
        archive = archive_options(root, store)
        if archive:
            env.update({"WORKER_" + k.upper(): v for k, v in archive.items()})
            env["WORKER_CONTENT_ARCHIVE"] = "true"
        if proxy:
            env.update(WORKER_LITELLM_BASE_URL=proxy[0], WORKER_LITELLM_MASTER_KEY=proxy[1])
        worker_cmd = [sys.executable, "-m", "portal_worker"]
        migrate = await asyncio.create_subprocess_exec(*worker_cmd, "migrate-clickhouse", env=env)
        if await migrate.wait() != 0:
            raise SystemExit("portal_worker migrate-clickhouse failed")
        worker = await asyncio.create_subprocess_exec(*worker_cmd, "run", env=env)
        try:
            idp = IdP(base_url, demo=bool(root))
            fake: FakeLiteLLM | None = None
            if not root:
                if os.getenv("E2E_REVIEW_PORT"):
                    from review_lab import ReviewLab

                    fake = ReviewLab()
                else:
                    fake = FakeLiteLLM()
            if fake is not None and not empty:
                fake.profiles = {
                    "s3": {"store": "example-objects"},
                    "gcs": {"store": "example-gcs"},
                    "redis-semantic": {"store": "example-index", "model": "index-vector"},
                    "valkey-semantic": {"store": "example-index", "model": "index-vector"},
                    "qdrant-semantic": {
                        "store": "example-index",
                        "model": "index-vector",
                        "dimensions": 1024,
                    },
                }
            hosted = demo_gateway.artifact() if root else None
            settings = Settings(
                # Archived probe runs have a different principal and no live channel.
                probe_receipts_file=(
                    ""
                    if root or empty or os.getenv("E2E_WHITE_LABEL") == "1"
                    else str(ROOT / "docs/verification/model-1214-live.jsonl")
                ),
                env="e2e",
                local_artifact=hosted,
                local_replicas=demo_gateway.replicas(hosted) if root else (),
                litellm_base_url=proxy[0] if proxy else "http://localhost:4000",
                litellm_master_key=SecretStr(proxy[1] if proxy else ""),
                subscription_bases=[] if root or empty else ["https://subscription.invalid/v1"],
                gateway_targets={}
                if root or empty
                else {
                    name: "https://demo.invalid/" + name
                    for name in (
                        "mcp.search",
                        "agent.assistant",
                        "pass.catalog",
                        "guard.service",
                        "guard.mask",
                    )
                },
                ledger_drill_file=str(root / "ledger-restore.json")
                if root
                else ""
                if empty
                else str(ROOT / "docs/verification/ledger-restore.json"),
                recovery_issuer=idp.issuer("recovery") if os.getenv("E2E_RECOVERY") == "1" else "",
                recovery_accounts={
                    _subject("recovery", name): _subject("staff", name)
                    for name in ("admin", "admin2")
                }
                if os.getenv("E2E_RECOVERY") == "1"
                else {},
                internal_control_enabled=os.getenv("E2E_WHITE_LABEL") != "1",
                database_url=database_url,
                valkey_url=valkey_url,
                clickhouse_url=clickhouse_url,
                clickhouse_database=ch_db,
                oidc_issuer=idp.issuer("staff"),
                oidc_customer_issuer=idp.issuer("customer"),
                web_client_id=CLIENT_ID,
                public_gateway_url="" if empty else f"{base_url}/v1",
                kyc_provider="sandbox",
                kyc_kek=SecretStr(f"k1:{base64.b64encode(local_secret(root, 'kyc.key')).decode()}"),
                kyc_digest_key=SecretStr(local_secret(root, "digest.key").hex()),
                channel_kek=SecretStr(f"k1:{base64.b64encode(kek).decode()}"),
                personal_origin=base_url if root else "",
                personal_opencode=os.getenv("E2E_OPENCODE", "") if root else "",
                alipay_app_id="",
                wechat_mchid="",
                sms_suppliers=SecretStr(""),
                smtp_host="",
                audit_anchor_bucket="",
                s3_endpoint=archive.get("s3_endpoint", ""),
                s3_access_key=archive.get("s3_access_key", ""),
                s3_secret_key=SecretStr(archive.get("s3_secret_key", "")),
                s3_bucket=archive.get("s3_bucket", "content"),
                content_kek=SecretStr(archive.get("content_kek", "")),
                content_transit_url=archive.get("content_transit_url", ""),
                content_transit_token_file=archive.get("content_transit_token_file", ""),
                content_transit_ca=archive.get("content_transit_ca", ""),
                payment_sandbox_secret=SecretStr(merchant_secret),
                local_clearing_socket=str(local / "clearing") if local else "",
                local_lab_socket=str(local / "controller") if local else "",
                scaling_file=str(root / "scaling.json")
                if root
                else os.getenv("E2E_SCALING_FILE", ""),
                job_metrics_interval_s=3600,
            )
            app = create_app(
                settings,
                token_verifier=idp.verifier(),
                litellm=fake.admin() if fake else None,
                vouchers=DiskVouchers(root / "vouchers") if root else MemoryObjects(),
            )
            if fake is not None and not empty:
                from portal_api.scaling import ScalingView

                app.state.demo_scaling = (
                    None
                    if settings.scaling_file
                    else ScalingView(
                        status="模拟扩容中",
                        name="本地演示",
                        minimum=3,
                        maximum=30,
                        current=3,
                        desired=5,
                        current_cpu=90,
                        target_cpu=60,
                        conditions=["模拟数据，不连接实际集群"],
                    )
                )

                @app.post("/e2e/downstream/sample")
                async def downstream_sample() -> dict[str, bool]:
                    # 仅测试台模拟已就绪的回调服务，不发任何外部通知。
                    await valkey.set(READY_KEY, "1", ex=180)
                    for index in range(51):
                        uid = f"batch-user-{index:02}"
                        fake.downstream.legacy[uid] = {
                            "user_id": uid,
                            "alias": uid,
                            "blocked": False,
                            "spend": index,
                        }
                    return {"ready": True}

                if os.getenv("E2E_DELIVERY") == "1":
                    from delivery_fixtures import mount_delivery_fixture

                    mount_delivery_fixture(app)
                if os.getenv("E2E_REVIEW_PORT") and isinstance(fake, ReviewLab):
                    fake.mount(app, valkey)
                mount_release_upstream(app, fake)
                mount_staff_fixtures(app, idp.headers)
                mount_catalog_fixture(app, idp.headers)
                mount_customer_fixtures(app, idp.headers)
            idp.mount(app)
            if fake is not None:
                mount_gateway(app, fake, valkey, fixtures=not empty)
            else:
                demo_gateway.mount(app)
            wrapped = app.router.lifespan_context

            @contextlib.asynccontextmanager
            async def lifespan(app: FastAPI) -> AsyncIterator[Any]:
                # 原 lifespan 建好数据库连接与支付渠道后，种子数据再走真实接口；完成前不接受请求
                async with wrapped(app) as state:
                    if root:
                        from demo_tasks import background

                        async with demo_gateway.connected(app), background(app):
                            (root / "initialized").touch(mode=0o600, exist_ok=True)
                            logger.info("Connected persistent portal to LiteLLM on %s", base_url)
                            yield state
                        return
                    if empty:
                        logger.info("Empty installation on %s", base_url)
                        yield state
                        return
                    await seed(app, idp)
                    if (
                        not root
                        and not settings.recovery_issuer
                        and os.getenv("E2E_PLAN_TRACES") == "1"
                    ):
                        from plan_meter import import_spans

                        await import_spans(app, idp, base_url)
                    async with app.state.sessionmaker.begin() as session:
                        # 预置的是既有商品。后续新建的价格或展示资料仍须走正式发布流程。
                        await session.execute(
                            text(
                                "INSERT INTO catalog_release(model,legacy) SELECT model,true"
                                " FROM model_listing WHERE NOT hidden AND model NOT LIKE 'exp/%' "
                                "ON CONFLICT DO NOTHING"
                            )
                        )
                        await session.execute(
                            text("""
                            INSERT INTO maintenance_run (task,started_at,finished_at,exit_code)
                            VALUES ('reconcile-ledger',now()-interval '2 minutes',now(),1),
                                   ('reconcile',now()-interval '1 hour',now()-interval '59 min',0),
                                   ('experiment-guard',now()-interval '1 minute',now(),0),
                                   ('shred-content',now()-interval '1 minute',now(),1),
                                   ('send-email',now()-interval '5 minutes',now(),0)
                        """)
                        )
                    logger.info("e2e harness ready on %s", base_url)
                    yield state

            app.router.lifespan_context = lifespan
            if root:
                from demo_site import mount

                mount(app, args.port)
            mount_spa(app, args.dist)  # 兜底路由，必须最后注册
            server = _Server(
                uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
            )
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, server.request_exit)
            await server.serve()
        finally:
            if worker.returncode is None:
                worker.send_signal(signal.SIGTERM)
                try:
                    await asyncio.wait_for(worker.wait(), 15)
                except TimeoutError:
                    worker.kill()
            await valkey.aclose()
            ch = ClickHouse.create(clickhouse_url, ch_db)
            if not root:
                with contextlib.suppress(Exception):
                    await ch.command(f"DROP DATABASE IF EXISTS {ch_db}", use_db=False)
            await ch.aclose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
