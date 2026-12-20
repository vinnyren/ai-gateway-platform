"""Translate explicitly approved chat names before native authentication.

The outer contract still sees the original bytes for idempotency. Auth, listing,
price selection, fallback and settlement see the same canonical model.
"""

import json

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateway_ext import admission

MAX_ALIAS_BODY = 8 * 1024 * 1024


def aliases() -> dict[str, str]:
    from litellm.proxy import proxy_server

    return admission.config(proxy_server).chat_aliases


def canonical(body: bytes, names: dict[str, str]) -> bytes:
    try:
        payload = json.loads(body)
        name = payload.get("model") if isinstance(payload, dict) else None
        if not isinstance(name, str) or name not in names:
            return body
        payload["model"] = names[name]
        return json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
    except (ValueError, RecursionError, UnicodeError):
        return body


class ChatAlias:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path", "").rstrip("/")
            not in ("/v1/chat/completions", "/chat/completions")
        ):
            return await self.app(scope, receive, send)
        names = aliases()
        headers = Headers(scope=scope)
        if (
            not names
            or "content-encoding" in headers
            or "application/json" not in headers.get("content-type", "").lower()
        ):
            return await self.app(scope, receive, send)
        buf = bytearray()
        more = True
        while more and len(buf) <= MAX_ALIAS_BODY:
            part = await receive()
            if part["type"] == "http.disconnect":
                return
            buf.extend(part.get("body", b""))
            more = part.get("more_body", False)
        body = bytes(buf)
        if not more and len(body) <= MAX_ALIAS_BODY:
            updated = canonical(body, names)
            if updated is not body:
                body = updated
                scope = {
                    **scope,
                    "headers": [
                        (k, v)
                        for k, v in scope["headers"]
                        if k.lower() not in {b"content-length", b"transfer-encoding"}
                    ]
                    + [(b"content-length", str(len(body)).encode())],
                }
        sent = False

        async def read() -> Message:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": more}

        await self.app(scope, read, send)
