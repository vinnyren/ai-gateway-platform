"""只包装推理入口。请求号从 ASGI 传到代理子任务，成功响应和 SSE 不做缓冲。"""

import asyncio
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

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
    413: ("request_too_large", "请缩短请求正文"),
    422: ("invalid_request_error", "请检查请求字段的类型和取值"),
    429: ("rate_limit_exceeded", "请降低并发，按 Retry-After 等待后重试"),
    504: ("timeout", "请缩短输入或输出长度，稍后重试"),
}


@dataclass
class RequestContext:
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    local_error: tuple[str, str] | None = None
    upstream_status: int | None = None
    fallback: bool = False
    retry_after: int = 1
    deadline: asyncio.Timeout | None = None
    started: float = field(default_factory=lambda: asyncio.get_running_loop().time())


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
    body = {"error": error, "request_id": ctx.request_id}
    if anthropic:
        body["type"] = "error"
    return JSONResponse(body, status)


class InferenceContract:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", "")).rstrip("/")
        if scope["type"] != "http" or path not in _ENDPOINTS:
            await self.app(scope, receive, send)
            return
        ctx = RequestContext()
        token = current.set(ctx)
        started = False
        replaced = False

        async def respond(event: Message) -> None:
            nonlocal started, replaced
            if replaced:
                return
            if event["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=event)
                headers["x-request-id"] = ctx.request_id
                status = event["status"]
                if status >= 400:
                    replaced = True
                    response = _error(status, ctx, path.endswith("/messages"))
                    for key, value in headers.items():
                        if key.startswith(("x-ratelimit-", "access-control-")) or key in (
                            "x-request-id",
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
                await self.app(scope, receive, respond)
        except TimeoutError:
            if started:
                # 已发 SSE 响应头，不能追加 JSON 或伪造成功结束。
                raise
            await respond({"type": "http.response.start", "status": 504, "headers": []})
        finally:
            current.reset(token)
