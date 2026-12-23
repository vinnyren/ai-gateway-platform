"""只包装推理入口。请求号从 ASGI 传到代理子任务，成功响应和 SSE 不做缓冲。"""

import asyncio
import logging
import os
import re
import time as clock
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from email.utils import format_datetime
from hashlib import sha256
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateway_ext import traffic
from gateway_ext.billing import _reject
from gateway_ext.cache_flights import Flight
from gateway_ext.publisher import _shared_client
from gateway_ext.replay import Replay
from gateway_ext.usage import token_principal
from gw_contracts import token_activity
from gw_contracts.admission import AdmissionLimits

_ENDPOINTS = {
    "/chat/completions",
    "/completions",
    "/messages",
    "/images/generations",
    "/audio/transcriptions",
    "/embeddings",
    "/models",
    "/responses",
    "/rank",
    "/rerank",
}
_ENDPOINTS |= {"/v1" + endpoint for endpoint in _ENDPOINTS}
_HINTS = {
    400: ("invalid_request_error", "请检查接口、输入格式和模型支持的参数"),
    401: ("authentication_error", "请检查令牌是否有效"),
    402: ("insufficient_quota", "请检查余额或联系管理员调整额度"),
    403: ("permission_denied", "请检查模型授权和访问策略"),
    404: ("not_found_error", "请检查模型别名和接口地址"),
    409: ("conflict", "检查幂等键和原请求号。新请求请使用新键"),
    410: ("version_retired", "此版本已退役，请将地址中的 /v1/ 改为 /v2/"),
    413: ("request_too_large", "请缩短请求正文"),
    422: ("invalid_request_error", "请检查请求字段的类型和取值"),
    429: ("rate_limit_exceeded", "请降低并发，按 Retry-After 等待后重试"),
    504: ("timeout", "请缩短输入或输出长度，稍后重试"),
}


@dataclass
class RequestContext:
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    local_error: tuple[str, str] | None = None
    local_status: int | None = None
    cost_blocked: bool = False
    upstream_status: int | None = None
    activity_token: uuid.UUID | None = None
    google_model: str = ""
    google_verified: bool = False
    pass_name: str = ""
    peer: str = ""
    forwarded: str = ""
    rank_finalize: Callable[[bool], Awaitable[None]] | None = None
    pass_finalize: Callable[[bool], Awaitable[None]] | None = None
    media_unit: str = ""
    media_quantity: int | None = None
    cached: bool = False
    cache_flight: Flight | None = None
    fallback: bool = False
    attempts: int = 0
    retryable: bool = False
    fallback_text: str = ""
    alias: str = ""
    stream: bool = False
    interrupted: bool = False
    upstream_started: float | None = None
    first_upstream: float | None = None
    upstream_error: dict[str, str] = field(default_factory=dict)
    rate_headers: dict[str, str] = field(default_factory=dict)
    retry_after: int = 1
    path: str = ""
    replay: Replay | None = None
    digest: str = ""
    sunset: str = ""
    deadline: asyncio.Timeout | None = None
    started: float = field(default_factory=lambda: asyncio.get_running_loop().time())

    def capture_error(self, exc: Exception) -> None:
        # 从 SDK 提取结构化错误分类；消息及请求参数可能带输入或凭据。
        self.upstream_error.clear()
        self.rate_headers.clear()
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            body = body.get("error", body)
        if isinstance(body, dict):
            for key in ("code", "type"):
                value = body.get(key)
                if isinstance(value, str) and re.fullmatch("[a-z][a-z0-9_]{0,63}", value):
                    self.upstream_error[key] = value
        headers = getattr(getattr(exc, "response", None), "headers", {}) or {}
        for key, value in headers.items():
            if (key.lower().startswith("x-ratelimit-") or key.lower() == "retry-after") and (
                re.fullmatch("[a-zA-Z0-9 .,:+-]{1,100}", str(value))
            ):
                self.rate_headers[key.lower()] = str(value)

    def static_reply(self) -> JSONResponse:
        self.fallback = True
        usage = {"input_tokens": 0, "output_tokens": 0}
        model = self.alias
        if self.path.endswith("/messages"):
            return JSONResponse(
                {
                    "id": "msg_" + self.request_id,
                    "type": "message",
                    "role": "assistant",
                    "model": model,
                    "content": [{"type": "text", "text": self.fallback_text}],
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "usage": usage,
                }
            )
        return JSONResponse(
            {
                "id": "chatcmpl-" + self.request_id,
                "object": "chat.completion",
                "created": int(clock.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": self.fallback_text},
                    }
                ],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
        )

    async def check(self, auth: Any, limits: AdmissionLimits) -> None:
        meta = getattr(auth, "metadata", None)
        if (
            self.activity_token is None
            and isinstance(meta, dict)
            and token_principal(meta)
            and os.getenv("GATEWAY_VALKEY_URL")
        ):
            try:
                token = uuid.UUID(str(meta["token_id"]))
                async with asyncio.timeout(1):
                    accepted = await token_activity.begin(_shared_client(), token, self.request_id)
            except (ValueError, KeyError) as exc:
                raise _reject(403, "token_identity_missing", "无法确认令牌身份") from exc
            except Exception as exc:
                raise _reject(503, "capacity_unavailable", "无法核对令牌状态") from exc
            if not accepted:
                raise _reject(401, "token_revoked", "令牌已撤销或到期，请使用新令牌")
            self.activity_token = token
        endpoint = self.path.removeprefix("/v1").removeprefix("/v2").strip("/")
        if endpoint == "rank":
            endpoint = "rerank"
        version = next((r for r in limits.endpoints if r.endpoint == endpoint), None)
        if self.path.startswith("/v2/"):
            meta = getattr(auth, "metadata", None)
            identity = token_principal(meta) if isinstance(meta, dict) else None
            if (
                not identity
                or not version
                or version.v2 == "off"
                or (version.v2 == "pilot" and identity[1] not in {str(t) for t in version.tenants})
            ):
                raise _reject(403, "version_not_allowed", "当前令牌未获此接口 v2 授权，请使用 v1")
        elif version and version.sunset:
            self.sunset = format_datetime(
                datetime.combine(version.sunset, time(), tzinfo=UTC), usegmt=True
            )
            if version.retire and datetime.now(UTC).date() >= version.sunset:
                raise _reject(410, "version_retired", "接口 v1 已停用，请迁移至 v2")
        if self.replay:
            await self.replay.claim(auth, self.request_id, self.digest, limits.idempotency_seconds)


current: ContextVar[RequestContext | None] = ContextVar("gateway_request", default=None)


def _error(status: int, ctx: RequestContext, anthropic: bool) -> JSONResponse:
    code, hint = _HINTS.get(status, ("api_error", "请稍后重试，持续失败时提供请求号给管理员"))
    kind = code
    message = "请求未成功"
    if ctx.local_error:
        code, message = ctx.local_error
        if code == "routing_policy_excluded":
            hint = "请管理员核对渠道评分、采购报价和路由规则"
        if code == "budget_exceeded":
            hint = "请联系管理员调整预算或等待下个预算周期"
    if anthropic:
        kind = {403: "permission_error", 429: "rate_limit_error", 413: "request_too_large"}.get(
            status, kind
        )
    error = {
        "type": kind if anthropic else code,
        "code": code,
        "message": message,
        "suggestion": hint,
        "request_id": ctx.request_id,
        # 不透传供应商原文，其中可能包含输入、凭据、内部模型或地址。
        "upstream_status": ctx.upstream_status,
        "upstream_error": ctx.upstream_error or None,
    }
    if ctx.replay and ctx.replay.original:
        error.update(original_request_id=ctx.replay.original, original_status=ctx.replay.status)
    body = {"error": error, "request_id": ctx.request_id}
    if anthropic:
        body["type"] = "error"
    return JSONResponse(body, status)


class InferenceContract:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", "")).rstrip("/")
        v2 = (
            path.startswith("/v2/")
            and not path.startswith("/v2/v1/")
            and path[3:] in _ENDPOINTS
            and path[3:] not in ("/rank", "/models")
        )
        passthrough = re.fullmatch(r"/portal-proxy/([a-zA-Z][a-zA-Z0-9_]{1,49})", path)
        google = re.fullmatch(
            r"/(?:v1beta/)?models/(.+):(generateContent|streamGenerateContent)", path
        )
        if scope["type"] != "http" or (
            path not in _ENDPOINTS and not v2 and not passthrough and not google
        ):
            await self.app(scope, receive, send)
            return
        ctx = RequestContext(path=path)
        headers_in = Headers(scope=scope)
        if google:
            ctx.google_model = google[1]
        if passthrough:
            ctx.pass_name = passthrough[1]
            ctx.peer = (scope.get("client") or ("",))[0]
            ctx.forwarded = ", ".join(headers_in.getlist("x-forwarded-for"))
        keys = headers_in.getlist("idempotency-key")
        if keys and scope["method"] == "POST":
            ctx.replay = Replay(keys[0] if len(keys) == 1 else "")
        if v2:
            canonical = "/v1" + path[3:]
            scope = {**scope, "path": canonical, "raw_path": canonical.encode()}
        digest = sha256(path.encode() + b"\0" + scope.get("query_string", b"") + b"\0")

        async def read() -> Message:
            chunk = await receive()
            if chunk["type"] == "http.disconnect":
                ctx.interrupted = True
            if ctx.replay and chunk["type"] == "http.request":
                digest.update(chunk.get("body", b""))
                ctx.digest = digest.hexdigest()
            return chunk

        final_status = "interrupted"
        token = current.set(ctx)
        started = False
        replaced = False
        overhead = None
        code = ""

        async def respond(event: Message) -> None:
            nonlocal started, replaced, final_status, overhead, code
            if replaced:
                return
            if event["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=event)
                headers["x-request-id"] = ctx.request_id
                headers["x-shuheng-api-version"] = "v2" if v2 else "v1"
                if ctx.sunset:
                    headers["sunset"] = ctx.sunset
                    headers["link"] = (
                        f'</v2/{path.removeprefix("/v1").strip("/")}>; rel="successor-version"'
                    )
                status = event["status"]
                ctx.stream |= "text/event-stream" in headers.get("content-type", "")
                headers["x-shuheng-attempts"] = str(ctx.attempts)
                # Router 可能把本地预算拒绝包装为通用的「无可用部署」。
                if status >= 400 and ctx.local_status is not None:
                    status = ctx.local_status
                if (
                    status == 429
                    and ctx.cost_blocked
                    and not ctx.attempts
                    and ctx.upstream_status is None
                    and not ctx.local_error
                    and ctx.local_status is None
                ):
                    # Router 将无合格供给归为 429，调整请求速率无法解决。
                    status = 503
                    ctx.local_error = ("routing_policy_excluded", "没有符合成本与质量要求的渠道")
                if google and 200 <= status < 300 and not ctx.google_verified:
                    status = ctx.local_status or 502
                    ctx.local_error = ctx.local_error or (
                        "google_unverified",
                        "未核验 Google 文本计量或审核结果",
                    )
                if passthrough and 200 <= status < 300:
                    if not ctx.pass_finalize or ctx.stream:
                        status = 502
                        ctx.local_error = ("pass_unverified", "未核验透传计量或收到流式响应")
                    else:
                        headers["x-shuheng-usage-unit"] = "request"
                        headers["x-shuheng-usage-quantity"] = "1"
                if 200 <= status < 300 and ctx.media_unit:
                    if not ctx.media_quantity:
                        status = 502
                        ctx.local_error = ("media_unverified", "未得到可核验的媒体计量或审核结果")
                    else:
                        headers["x-shuheng-usage-unit"] = ctx.media_unit
                        headers["x-shuheng-usage-quantity"] = str(ctx.media_quantity)
                final_status = str(status)
                if status >= 400:
                    replaced = True
                    static = bool(
                        ctx.fallback_text
                        and ctx.retryable
                        and not ctx.local_error
                        and (status >= 500 or status in (408, 429))
                        and not ctx.stream
                        and path.endswith(("/chat/completions", "/messages"))
                    )
                    if static:
                        response = ctx.static_reply()
                        final_status = "200"
                        response.headers["x-shuheng-fallback"] = "static"
                    else:
                        response = _error(status, ctx, path.endswith("/messages"))
                        code = (
                            ctx.local_error[0]
                            if ctx.local_error
                            else _HINTS.get(status, ("api_error", ""))[0]
                        )
                    for key, value in ctx.rate_headers.items():
                        response.headers[key] = value
                    for key, value in headers.items():
                        if key.startswith(("x-ratelimit-", "access-control-")) or key in (
                            "x-request-id",
                            "sunset",
                            "link",
                            "x-shuheng-attempts",
                            "x-shuheng-api-version",
                            "retry-after",
                            "www-authenticate",
                            "vary",
                        ):
                            response.headers[key] = value
                    if status == 429:
                        response.headers.setdefault("x-ratelimit-remaining-requests", "0")
                    if status == 429 and not response.headers.get("retry-after"):
                        response.headers["retry-after"] = str(ctx.retry_after)
                    await response(scope, receive, send)
                    return
                headers["x-shuheng-cache"] = "hit" if ctx.cached else "miss"
                if ctx.fallback:
                    headers["x-shuheng-fallback"] = "true"
            if (
                event["type"] == "http.response.body"
                and event.get("body")
                and overhead is None
                and ctx.first_upstream is not None
                and ctx.upstream_started is not None
            ):
                now = asyncio.get_running_loop().time()
                overhead = (
                    max(0, now - ctx.first_upstream + ctx.upstream_started - ctx.started) * 1000
                )
            await send(event)

        try:
            async with asyncio.timeout(None) as deadline:
                ctx.deadline = deadline
                await self.app(scope, read, respond)
        except TimeoutError:
            if started:
                final_status = "interrupted"
                # 已发 SSE 响应头，不能追加 JSON 或伪造成功结束。
                raise
            await respond({"type": "http.response.start", "status": 504, "headers": []})
        except BaseException:
            final_status = "interrupted"
            raise
        finally:
            if ctx.interrupted and ctx.stream:
                final_status = "interrupted"
            traffic.samples.append(
                traffic.Sample(
                    "/portal/proxy" if passthrough else "/google/generate" if google else path,
                    final_status,
                    ctx.stream,
                    ctx.attempts,
                    ctx.fallback,
                    (asyncio.get_running_loop().time() - ctx.started) * 1000,
                    overhead,
                    "stream_interrupted" if final_status == "interrupted" else code,
                    cached=ctx.cached,
                    media_quantity=ctx.media_quantity or 0,
                )
            )
            if ctx.cache_flight:
                ctx.cache_flight.finish(ctx.cached)
            current.reset(token)
            if ctx.activity_token:
                try:
                    async with asyncio.timeout(1):
                        await asyncio.shield(
                            token_activity.finish(
                                _shared_client(), ctx.activity_token, ctx.request_id
                            )
                        )
                except Exception:
                    logging.getLogger(__name__).warning("token lease release unavailable")
            try:
                if finish := ctx.pass_finalize or ctx.rank_finalize:
                    ctx.pass_finalize = ctx.rank_finalize = None
                    await finish(final_status.startswith("2"))
            finally:
                if ctx.replay:
                    await ctx.replay.finish(ctx.request_id, final_status)
