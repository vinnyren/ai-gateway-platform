"""本地模型工具和智能体入口。每次执行重新进入本机受控模型路径，不接受 URL 或任意代理参数。"""

import asyncio
import json
import re
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse, Response

from gateway_ext import harness
from gateway_ext.batches import _local
from gateway_ext.downstream import is_customer_call
from gw_contracts.customer_management import attribution

MODEL = r"^[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}$"
TOOL = "shuheng_generate"
OPTIONS = {"Cache-Control": "no-store"}


class Invocation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model: str = Field(pattern=MODEL)
    prompt: str = Field(min_length=1, max_length=8192)
    max_tokens: int = Field(default=256, strict=True, ge=1, le=8192)


async def _models(request: Request) -> list[str]:
    credentials = request.headers.getlist("authorization")
    if len(credentials) != 1 or not credentials[0].lower().startswith("bearer sk-"):
        raise HTTPException(401, "请提供网关令牌")
    if is_customer_call() or attribution.get():
        raise HTTPException(403, "仅支持直接签发的门户令牌")
    try:
        async with asyncio.timeout(5), _local(request) as client:
            result = await client.get("/v1/models")
        if not result.is_success:
            raise HTTPException(403, "请核对令牌及模型范围")
        return [
            row["id"]
            for row in result.json()["data"]
            if isinstance(row.get("id"), str) and re.fullmatch(MODEL, row["id"])
        ]
    except (ValueError, KeyError, TypeError, AttributeError, TimeoutError, httpx.HTTPError) as exc:
        raise HTTPException(503, "模型授权信息暂不可用") from exc


def _answer(message: Any, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(message, headers=OPTIONS | (headers or {}))


def _error(uid: Any, code: int, message: str) -> JSONResponse:
    return _answer({"jsonrpc": "2.0", "id": uid, "error": {"code": code, "message": message}})


async def _body(request: Request) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        if len(chunk) + len(raw) > 65536:
            raise HTTPException(413, "工具请求最多 64 KiB")
        raw.extend(chunk)
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise HTTPException(400, "请核对消息结构")


async def _invoke(
    request: Request, kind: harness.Access, data: Invocation, models: list[str]
) -> tuple[dict[str, Any], dict[str, str]]:
    if data.model not in models:
        raise HTTPException(403, "令牌未开放所选模型")
    headers = {}
    if keys := request.headers.getlist("idempotency-key"):
        if len(keys) != 1:
            raise HTTPException(400, "请仅提交一个幂等键")
        headers["idempotency-key"] = keys[0]
    token = harness.active.set(kind)
    used = 0
    status = 503
    try:
        async with _local(request) as client:
            result = await client.post(
                "/v1/chat/completions",
                json={
                    "model": data.model,
                    "messages": [{"role": "user", "content": data.prompt}],
                    "stream": False,
                    "max_tokens": data.max_tokens,
                },
                headers=headers,
            )
        forwarded = {
            k: v
            for k, v in result.headers.items()
            if k in {"x-request-id", "retry-after", "x-shuheng-cache", "x-shuheng-fallback"}
            or k.startswith("x-ratelimit-")
        }
        forwarded["x-shuheng-harness"] = kind
        if not result.is_success:
            status = result.status_code if result.is_error else 502
            raise HTTPException(status, "模型调用未完成，请凭请求号核查", headers=forwarded)
        body = result.json()
        usage = body.get("usage", {}).get("total_tokens")
        if type(usage) is int and usage >= 0:
            used = usage
        choice = body["choices"][0]
        answer = choice["message"].get("content")
        if choice.get("finish_reason") == "content_filter" or not isinstance(answer, str):
            status = 422
            raise HTTPException(status, "没有可交付的文本结果", headers=forwarded)
        status = 200
        return {
            "answer": answer,
            "tokens": used,
            "request_id": forwarded.get("x-request-id", ""),
        }, forwarded
    except (
        httpx.HTTPError,
        TimeoutError,
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        AttributeError,
    ) as exc:
        raise HTTPException(503, "模型接口暂不可用") from exc
    finally:
        harness.samples.append((kind, status, used))
        harness.active.reset(token)


def endpoints() -> APIRouter:
    router = APIRouter(prefix="/v1/shuheng", tags=["ShuHeng agent"])

    @router.post("/agent")
    async def agent(request: Request) -> JSONResponse:
        models = await _models(request)
        try:
            fields = Invocation.model_validate(await _body(request))
        except ValidationError as exc:
            raise HTTPException(422, "请核对模型、输入文本和输出长度") from exc
        result, headers = await _invoke(request, "agent", fields, models)
        return _answer(result, headers)

    @router.post("/mcp")
    async def mcp(request: Request) -> Response:
        models = await _models(request)
        body = await _body(request)
        uid = body.get("id")
        method = body.get("method")
        if body.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return _error(None, -32600, "请使用 JSON-RPC 2.0")
        if method == "notifications/initialized":
            return Response(status_code=202, headers=OPTIONS)
        if type(uid) not in (str, int):
            return _error(None, -32600, "请提供请求编号")
        packet = {"jsonrpc": "2.0", "id": uid}
        params = body.get("params") or {}
        if not isinstance(params, dict):
            return _error(uid, -32602, "请核对参数")
        if method == "initialize":
            version = params.get("protocolVersion")
            return _answer(
                packet
                | {
                    "result": {
                        "protocolVersion": version
                        if version in ("2025-03-26", "2025-06-18", "2025-11-25")
                        else "2025-06-18",
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "shuheng", "version": "1.0.0"},
                    }
                }
            )
        if method == "ping":
            return _answer(packet | {"result": {}})
        if method == "tools/list":
            schema = Invocation.model_json_schema()
            schema["properties"]["model"]["enum"] = models
            return _answer(
                packet
                | {
                    "result": {
                        "tools": [
                            {
                                "name": TOOL,
                                "description": "使用已授权的对话模型生成文本，按量计费。",
                                "inputSchema": schema,
                            }
                        ]
                        if models
                        else []
                    }
                }
            )
        if method != "tools/call":
            return _error(uid, -32601, "不支持该方法")
        try:
            if params.get("name") != TOOL:
                raise ValueError
            fields = Invocation.model_validate(params.get("arguments"))
        except ValueError:
            return _error(uid, -32602, "请核对工具名、模型、文本和输出长度")
        result, headers = await _invoke(request, "mcp", fields, models)
        return _answer(
            packet
            | {
                "result": {
                    "content": [{"type": "text", "text": result["answer"]}],
                    "isError": False,
                    "_meta": {
                        "shuheng/tokens": result["tokens"],
                        "shuheng/request_id": result["request_id"],
                    },
                }
            },
            headers,
        )

    @router.post("/a2a/{model:path}/message/send")
    async def send(model: str, request: Request) -> JSONResponse:
        models = await _models(request)
        body = await _body(request)
        uid = body.get("id")
        if body.get("jsonrpc") != "2.0" or type(uid) not in (int, str):
            return _error(None, -32600, "请核对 JSON-RPC 请求编号")
        if body.get("method") != "message/send":
            return _error(uid, -32601, "此入口仅支持同步消息")
        try:
            msg = body["params"]["message"]
            parts = msg["parts"]
            if (
                msg.get("role") != "user"
                or not isinstance(parts, list)
                or not all(
                    isinstance(p, dict)
                    and p.get("kind") == "text"
                    and isinstance(p.get("text"), str)
                    for p in parts
                )
            ):
                raise ValueError
            fields = Invocation(model=model, prompt="\n".join(p["text"] for p in parts))
        except (KeyError, TypeError, ValueError, AttributeError):
            return _error(uid, -32602, "请提交用户文本消息")
        result, headers = await _invoke(request, "a2a", fields, models)
        return _answer(
            {
                "jsonrpc": "2.0",
                "id": uid,
                "result": {
                    "kind": "message",
                    "role": "agent",
                    "messageId": uuid.uuid4().hex,
                    "parts": [{"kind": "text", "text": result["answer"]}],
                    "metadata": {"request_id": result["request_id"], "tokens": result["tokens"]},
                },
            },
            headers,
        )

    return router
