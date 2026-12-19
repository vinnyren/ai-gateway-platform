"""只包装推理入口。请求号从 ASGI 传到代理子任务，成功响应和 SSE 不做缓冲。"""

import asyncio
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from email.utils import format_datetime
from hashlib import sha256
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateway_ext.billing import _reject
from gateway_ext.replay import Replay
from gateway_ext.usage import token_principal
from gw_contracts.admission import AdmissionLimits

_ENDPOINTS = {
    "/chat/completions",
    "/completions",
    "/messages",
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
    upstream_status: int | None = None
    fallback: bool = False
    retry_after: int = 1
    path: str = ""
    replay: Replay | None = None
    digest: str = ""
    sunset: str = ""
    deadline: asyncio.Timeout | None = None
    started: float = field(default_factory=lambda: asyncio.get_running_loop().time())

    async def check(self, auth: Any, limits: AdmissionLimits) -> None:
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
        if self.replay:
            await self.replay.claim(auth, self.request_id, self.digest, limits.idempotency_seconds)


current: ContextVar[RequestContext | None] = ContextVar("gateway_request", default=None)


def _error(status: int, ctx: RequestContext, anthropic: bool) -> JSONResponse:
    code, hint = _HINTS.get(status, ("api_error", "请稍后重试，持续失败时提供请求号给管理员"))
    kind = code
    message = "请求未成功"
    if ctx.local_error:
        code, message = ctx.local_error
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
        if scope["type"] != "http" or (path not in _ENDPOINTS and not v2):
            await self.app(scope, receive, send)
            return
        ctx = RequestContext(path=path)
        headers_in = Headers(scope=scope)
        keys = headers_in.getlist("idempotency-key")
        if keys and scope["method"] == "POST":
            ctx.replay = Replay(keys[0] if len(keys) == 1 else "")
        if v2:
            canonical = "/v1" + path[3:]
            scope = {**scope, "path": canonical, "raw_path": canonical.encode()}
        digest = sha256(path.encode() + b"\0" + scope.get("query_string", b"") + b"\0")

        async def read() -> Message:
            chunk = await receive()
            if ctx.replay and chunk["type"] == "http.request":
                digest.update(chunk.get("body", b""))
                ctx.digest = digest.hexdigest()
            return chunk

        final_status = "interrupted"
        token = current.set(ctx)
        started = False
        replaced = False

        async def respond(event: Message) -> None:
            nonlocal started, replaced, final_status
            if replaced:
                return
            if event["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=event)
                headers["x-request-id"] = ctx.request_id
                headers["x-shuheng-api-version"] = "v2" if v2 else "v1"
                if ctx.sunset:
                    headers["sunset"] = ctx.sunset
                status = event["status"]
                # Router 可能把本地预算拒绝包装为通用的「无可用部署」。
                if status >= 400 and ctx.local_status is not None:
                    status = ctx.local_status
                final_status = str(status)
                if status >= 400:
                    replaced = True
                    response = _error(status, ctx, path.endswith("/messages"))
                    for key, value in headers.items():
                        if key.startswith(("x-ratelimit-", "access-control-")) or key in (
                            "x-request-id",
                            "sunset",
                            "x-shuheng-api-version",
                            "retry-after",
                            "www-authenticate",
                            "vary",
                        ):
                            response.headers[key] = value
                    if status == 429 and not response.headers.get("retry-after"):
                        response.headers["retry-after"] = str(ctx.retry_after)
                    await response(scope, receive, send)
                    return
                if ctx.fallback:
                    headers["x-shuheng-fallback"] = "true"
            await send(event)

        try:
            async with asyncio.timeout(None) as deadline:
                ctx.deadline = deadline
                await self.app(scope, read, respond)
        except TimeoutError:
            if started:
                # 已发 SSE 响应头，不能追加 JSON 或伪造成功结束。
                raise
            await respond({"type": "http.response.start", "status": 504, "headers": []})
        except BaseException:
            final_status = "interrupted"
            raise
        finally:
            current.reset(token)
            if ctx.replay:
                await ctx.replay.finish(ctx.request_id, final_status)
