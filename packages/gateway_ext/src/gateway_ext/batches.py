"""小批量文本推理。逐行经过本机标准 ASGI 入口，每行单独鉴权、限流、审核、计量。

批次只保存进度、单次请求号与用量，输入和输出仅在当前连接内传递。取消后不再发起下一行。
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from hashlib import sha256
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse, StreamingResponse

from gateway_ext.downstream import is_customer_call
from gateway_ext.publisher import _shared_client
from gw_contracts.customer_management import attribution

MAX_BYTES = 256 * 1024
TTL = 86400
logger = logging.getLogger(__name__)


class Item(BaseModel):
    line: int
    status: int
    request_id: str
    tokens: int | None = None


class Batch(BaseModel):
    id: uuid.UUID
    total: int
    state: Literal["running", "completed", "cancelled", "interrupted"] = "running"
    items: list[Item] = Field(default_factory=list)


def _local(request: Request) -> httpx.AsyncClient:
    # 请求连同原客户端 IP 和服务端识别所需的转发链重新进入本机，禁止请求指定目标地址。
    headers = {"authorization": request.headers["authorization"]}
    forwarded = request.headers.getlist("x-forwarded-for")
    if forwarded:
        headers["x-forwarded-for"] = ", ".join(forwarded)
    peer = request.client
    if not peer:
        raise HTTPException(403, "无法识别来源")
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=request.app, client=(peer.host, peer.port)),
        base_url="http://gateway.local",
        headers=headers,
        follow_redirects=False,
        trust_env=False,
    )


async def _own(request: Request, uid: uuid.UUID) -> str:
    authorization = request.headers.getlist("authorization")
    if len(authorization) != 1 or not authorization[0].lower().startswith("bearer sk-"):
        raise HTTPException(401, "请提供网关令牌")
    if is_customer_call() or attribution.get():
        raise HTTPException(403, "仅支持直接签发的门户令牌")
    try:
        async with asyncio.timeout(5), _local(request) as client:
            response = await client.get("/v1/models")
        if not response.is_success:
            raise HTTPException(403, "令牌不可用或无权访问模型")
    except (TimeoutError, httpx.HTTPError) as exc:
        raise HTTPException(503, "暂时无法核验令牌") from exc
    digest = sha256((uid.hex + authorization[0].partition(" ")[2]).encode()).hexdigest()
    return "gw:batch:" + digest


async def _store(cache: Any, key: str, batch: Batch) -> None:
    async with asyncio.timeout(0.5):
        await cache.set(key, batch.model_dump_json(), ex=TTL)


async def _read(cache: Any, key: str) -> Batch:
    async with asyncio.timeout(0.5):
        raw = await cache.get(key)
    if not raw:
        raise HTTPException(404, "未找到批次或已过期")
    return Batch.model_validate_json(raw)


async def _prompts(request: Request) -> list[str]:
    if request.headers.get("content-type", "").partition(";")[0].lower() != "text/plain":
        raise HTTPException(415, "请上传 UTF-8 纯文本")
    content = bytearray()
    async for chunk in request.stream():
        if len(chunk) + len(content) > MAX_BYTES:
            raise HTTPException(413, "批量文件最多 256 KiB")
        content.extend(chunk)
    try:
        lines = [s.strip() for s in content.decode("utf-8-sig").splitlines() if s.strip()]
    except UnicodeError as exc:
        raise HTTPException(422, "文件须使用 UTF-8 编码") from exc
    if not 1 <= len(lines) <= 50 or any(len(s) > 8192 or "\0" in s for s in lines):
        raise HTTPException(422, "请提交 1 至 50 行，每行最多 8192 个字符")
    return lines


def _packet(batch: Batch, text: str | None = None) -> str:
    return (
        json.dumps({"batch": batch.model_dump(mode="json"), "output": text}, ensure_ascii=False)
        + "\n"
    )


async def _run(
    cache: Any,
    request: Request,
    key: str,
    batch: Batch,
    prompts: list[str],
    model: str,
    max_tokens: int,
) -> AsyncIterator[str]:
    try:
        yield _packet(batch)
        async with _local(request) as client:
            for number, content in enumerate(prompts, 1):
                async with asyncio.timeout(0.5):
                    cancelled = await cache.exists(key + ":cancel")
                if cancelled:
                    batch.state = "cancelled"
                    break
                response = await client.post(
                    "/v1/chat/completions",
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": content}],
                        "max_tokens": max_tokens,
                        "stream": False,
                    },
                    headers={"idempotency-key": f"batch:{batch.id.hex}:{number}"},
                )
                row = Item(
                    line=number,
                    status=response.status_code,
                    request_id=response.headers.get("x-request-id", ""),
                )
                text = None
                if response.is_success:
                    data = response.json()
                    tokens = (data.get("usage") or {}).get("total_tokens")
                    row.tokens = tokens if type(tokens) is int and tokens >= 0 else None
                    choice = (data.get("choices") or [{}])[0]
                    value = (choice.get("message") or {}).get("content")
                    if choice.get("finish_reason") == "content_filter":
                        row.status = 400
                    elif isinstance(value, str):
                        text = value
                batch.items.append(row)
                await _store(cache, key, batch)
                yield _packet(batch, text)
                if row.status in (401, 402, 403, 429, 503):
                    batch.state = "interrupted"
                    break
            else:
                batch.state = "completed"
    except Exception:
        logger.warning("batch interrupted batch_id=%s", batch.id)
    finally:
        if batch.state == "running":
            batch.state = "interrupted"
        await _store(cache, key, batch)
    yield _packet(batch)


def endpoints(cache_client: Any = None) -> APIRouter:
    router = APIRouter(prefix="/v1/shuheng/batches", tags=["ShuHeng batch"])

    @router.post("")
    async def submit(
        request: Request,
        model: str = Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$"),
        max_tokens: int = Query(ge=1, le=8192),
    ) -> StreamingResponse:
        cache = cache_client if cache_client is not None else _shared_client()
        uid = uuid.uuid4()
        key = await _own(request, uid)
        prompts = await _prompts(request)
        batch = Batch(id=uid, total=len(prompts))
        await _store(cache, key, batch)
        return StreamingResponse(
            _run(cache, request, key, batch, prompts, model, max_tokens),
            status_code=202,
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.get("/{uid}")
    async def status(request: Request, uid: uuid.UUID) -> JSONResponse:
        cache = cache_client if cache_client is not None else _shared_client()
        batch = await _read(cache, await _own(request, uid))
        return JSONResponse(batch.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @router.post("/{uid}/cancel")
    async def cancel(request: Request, uid: uuid.UUID) -> JSONResponse:
        key = await _own(request, uid)
        cache = cache_client if cache_client is not None else _shared_client()
        batch = await _read(cache, key)
        if batch.state == "running":
            async with asyncio.timeout(0.5):
                await cache.set(key + ":cancel", "1", ex=TTL)
        return JSONResponse(batch.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    return router
