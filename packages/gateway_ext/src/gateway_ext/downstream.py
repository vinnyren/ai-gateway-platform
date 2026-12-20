"""门户令牌在网关完成归因并移除客户头，仅实验令牌进入 LiteLLM 客户层。"""

import asyncio
import hashlib
import hmac
import logging
import os
import re
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from gateway_ext.billing import _reject
from gateway_ext.publisher import _shared_client
from gw_contracts import digest
from gw_contracts.customer_management import (
    AUTH_PREFIX,
    ISOLATION,
    PENDING,
    RECEIPTS,
    Isolation,
    PortalBudgetEvent,
    PortalIdentity,
    attribution,
)
from gw_contracts.downstream import (
    ACCESS_KEY,
    DELIVERIES,
    IDENTIFIER_PATTERN,
    READY_KEY,
    CustomerAccess,
    CustomerDelivery,
)
from gw_contracts.events import CUSTOMER_ORG_FIELD
from gw_contracts.litellm_admin import hash_key

_ORG = "x-litellm-customer-org-alias"
_MEMBER = "x-litellm-customer-member-id"
_TEAM = "x-litellm-customer-team-id"
_IDENTITY = (_ORG, _MEMBER, _TEAM)
_PLATFORM = tuple(h.replace("x-litellm-", "x-shuheng-") for h in _IDENTITY)
_HEADERS = (*_IDENTITY, *_PLATFORM)
_logger = logging.getLogger(__name__)
_identity: ContextVar[tuple[CustomerAccess, str, str, str | None] | None] = ContextVar(
    "downstream_identity", default=None
)


class CustomerGate:
    """透明 ASGI 中间件，不读、缓存或改写请求体与流式响应。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if not any(h in headers for h in _HEADERS):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        try:
            identity = await self.authorize(headers)
        except Exception:
            await JSONResponse({"detail": "客户身份校验暂不可用"}, status_code=503)(
                scope, receive, send
            )
            return
        if isinstance(identity, PortalIdentity):
            clean = [
                (k, v) for k, v in scope["headers"] if k.decode("latin-1").lower() not in _HEADERS
            ]
            ctx = attribution.set(identity)
            try:
                await self.app({**scope, "headers": clean}, receive, send)
            finally:
                attribution.reset(ctx)
            return
        if identity is None:
            await JSONResponse({"detail": "应用令牌或客户标识无效"}, status_code=403)(
                scope, receive, send
            )
            return
        token = _identity.set(identity)
        try:
            await self.app(scope, receive, send)
        finally:
            _identity.reset(token)

    @staticmethod
    async def authorize(
        headers: Headers,
    ) -> tuple[CustomerAccess, str, str, str | None] | PortalIdentity | None:
        platform = any(h in headers for h in _PLATFORM)
        if platform and any(h in headers for h in _IDENTITY):
            return None
        if any(len(headers.getlist(h)) > 1 for h in (*_HEADERS, "authorization")):
            return None
        if any(
            h in headers
            for h in (
                "x-api-key",
                "api-key",
                "x-goog-api-key",
                "ocp-apim-subscription-key",
                "x-litellm-api-key",
            )
        ):
            return None
        first, second, third = _PLATFORM if platform else _IDENTITY
        org, member = headers.get(first, ""), headers.get(second, "")
        team = headers.get(third)
        invalid = any(
            not re.fullmatch(IDENTIFIER_PATTERN, value)
            for value in (org, member, team)
            if value is not None
        )
        scheme, _, key = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not key.startswith("sk-"):
            return None
        digest = hash_key(key)
        async with asyncio.timeout(1):
            client = _shared_client()
            raw = await client.get(ACCESS_KEY)
            access = CustomerAccess.model_validate_json(raw) if raw else CustomerAccess()
            if access.token_id and hmac.compare_digest(access.key_hash, digest):
                if invalid or platform or (access.org_alias and org != access.org_alias):
                    return None
                return access, org, member, team
            raw = await client.get(AUTH_PREFIX + digest)
            try:
                mapped = PortalIdentity.model_validate_json(raw) if raw else None
            except ValueError:
                mapped = None
            if (
                mapped
                and not invalid
                and mapped.alias == org
                and mapped.member_alias == member
                and (team is None or team == mapped.team)
            ):
                return mapped
            # 绝不记录原始请求头、密钥、哈希或未验证的客户标识。
            event = Isolation(
                at=int(time.time() * 1000),
                reason=(
                    "unknown_key"
                    if not mapped
                    else "missing_headers"
                    if not org or not member
                    else "invalid_headers"
                    if invalid
                    else "identity_mismatch"
                ),
                org=mapped.org if mapped else None,
                member=mapped.member if mapped else None,
            )
            await client.lpush(ISOLATION, event.model_dump_json())
            await client.ltrim(ISOLATION, 0, 999)
            await client.expire(ISOLATION, 30 * 86400)
            return None


def is_customer_call() -> bool:
    return _identity.get() is not None


def check_customer(auth: Any) -> None:
    """二次比对 LiteLLM 解析的实际身份。严格模式下容量不足时拒绝未完整记账的推理。"""
    mapped = attribution.get()
    if mapped:
        metadata = getattr(auth, "metadata", None) or {}
        if (
            metadata.get("kind") != "customer"
            or metadata.get("token_id") != mapped.token
            or metadata.get(CUSTOMER_ORG_FIELD) != mapped.org
            or metadata.get("member_id") != mapped.member
            or getattr(auth, "team_id", None) != f"org-{mapped.org}"
        ):
            raise _reject(403, "invalid_customer", "实际令牌或团队与客户归属不一致")
    identity = _identity.get()
    resolved = getattr(auth, "customer_hierarchy", None)
    if identity is None:
        if resolved and getattr(resolved, "customer_org_id", None):
            raise _reject(403, "invalid_customer", "客户身份未通过入口校验")
        return
    access, org, member, team = identity
    if (getattr(auth, "metadata", None) or {}).get("token_id") != str(access.token_id):
        raise _reject(403, "invalid_customer", "应用令牌不匹配")
    pairs = [(org, "customer_org_alias"), (member, "customer_member_id")]
    if team:
        pairs.append((team, "customer_team_id"))
    for expected, field in pairs:
        actual = getattr(resolved, field, None)
        if actual is None and not access.strict:
            continue
        if actual != expected:
            raise _reject(403, "customer_untracked", "客户身份未完整登记，请检查容量和归属")


def webhook_config() -> tuple[str, bytes] | None:
    url = os.getenv("GATEWAY_CUSTOMER_WEBHOOK_URL", "")
    secret = os.getenv("GATEWAY_CUSTOMER_WEBHOOK_SECRET", "").encode()
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
        or parsed.query
        or len(secret) < 32
    ):
        return None
    return url, secret


async def announce_signer() -> None:
    """短期状态仅表明有已配置的实例在线，地址和签名密钥永不出网关。"""
    while True:
        if webhook_config():
            try:
                await _shared_client().set(READY_KEY, "1", ex=90)
                queued = await dispatch_digest()
                risk = await dispatch_digest(risk=True)
                if await dispatch_portal_event() or queued or risk:
                    continue
            except Exception:
                _logger.warning("customer webhook status unavailable")
        await asyncio.sleep(3)


async def budget_event(event: Any) -> None:
    if event.scope not in {"customer_org", "customer_team", "customer_member"}:
        return
    client = _shared_client()
    raw = await client.get(ACCESS_KEY)
    if not raw or not CustomerAccess.model_validate_json(raw).webhook:
        return
    result = CustomerDelivery(
        at=datetime.now(UTC),
        event=event.event,
        scope=event.scope,
        entity_id=event.entity_id,
        status="unconfigured",
        attempts=0,
    )
    await _deliver(event, result, DELIVERIES)


async def _deliver(
    event: Any, result: CustomerDelivery | digest.DigestResult, receipts: str | None
) -> None:
    client = _shared_client()
    if config := webhook_config():
        url, secret = config
        payload = event.model_dump_json().encode()
        signature = hmac.digest(secret, payload, "sha256").hex()
        headers = {
            "content-type": "application/json",
            "x-gateway-signature": f"sha256={signature}",
            "idempotency-key": hashlib.sha256(payload).hexdigest(),
        }
        result.status = "failed"
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=3) as http:
            for delay in (0, 0.25, 1):
                await asyncio.sleep(delay)
                result.attempts += 1
                try:
                    async with (
                        asyncio.timeout(4),
                        http.stream("POST", url, content=payload, headers=headers) as response,
                    ):
                        result.http_status = response.status_code
                        if response.is_success:
                            result.status = "delivered"
                            break
                        if response.status_code < 500 and response.status_code not in {408, 429}:
                            break
                except (httpx.HTTPError, TimeoutError):
                    result.http_status = None
    if receipts is None:
        return
    async with client.pipeline() as pipe:
        pipe.lpush(receipts, result.model_dump_json())
        pipe.ltrim(receipts, 0, 99)
        pipe.expire(receipts, 30 * 86400)
        await pipe.execute()


# 领取一个事件，网关宕机时 60 秒后由其他实例重试，重复请求用同一幂等键。
_CLAIM = """
local item = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, 1)[1]
if item then redis.call('ZADD', KEYS[1], ARGV[2], item) end
return item
"""


async def dispatch_portal_event() -> bool:
    client = _shared_client()
    now = int(time.time() * 1000)
    data = await client.eval(_CLAIM, 1, PENDING, now, now + 60000)
    if not data:
        return False
    event = PortalBudgetEvent.model_validate_json(data)
    receipt = CustomerDelivery(
        at=datetime.now(UTC),
        event=event.event,
        scope=event.scope,
        entity_id=event.entity_id,
        status="unconfigured",
        attempts=0,
    )
    await _deliver(event, receipt, RECEIPTS)
    await client.zrem(PENDING, data)
    return True


async def dispatch_digest(*, risk: bool = False) -> bool:
    client = _shared_client()
    now = int(time.time() * 1000)
    queue = digest.RISK_PENDING if risk else digest.PENDING
    data = await client.eval(_CLAIM, 1, queue, now, now + 60000)
    if not data:
        return False
    model = digest.RiskEvent if risk else digest.DigestEvent
    event = model.model_validate_json(data)
    key = digest.RECEIPT + str(event.id)
    result = digest.DigestResult()
    if event.expires <= datetime.now(UTC):
        result.status = "expired"
    elif not await client.exists(key):
        await _deliver(event, result, None)
        if result.status == "unconfigured":
            return False
    async with client.pipeline() as pipe:
        pipe.set(key, result.model_dump_json(), ex=10 * 86400, nx=True)
        pipe.zrem(queue, data)
        await pipe.execute()
    return True
