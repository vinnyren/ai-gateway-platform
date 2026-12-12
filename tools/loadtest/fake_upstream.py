"""压测用假上游：OpenAI 兼容的 /v1/chat/completions，时延可配，带完整 usage。

不调用任何真实模型，只模拟上游的时序：非流式按 ``FAKE_LATENCY_MS`` 返回；流式先等
``FAKE_TTFT_MS`` 下发首块，再每隔 ``FAKE_CHUNK_INTERVAL_MS`` 下发一块，共 ``FAKE_CHUNKS`` 块，
末尾带 usage（不论客户端是否要求 include_usage，与方舟行为一致，见 PoC 报告 #2）。

压测时假上游不能成为瓶颈：用纯 Starlette、预先序列化好的响应体，多 worker 运行：

    uvicorn fake_upstream:app --app-dir tools/loadtest --port 9000 --workers 2 \
        --no-access-log --log-level warning
"""

import asyncio
import json
import os
import time
import uuid
from collections.abc import AsyncIterator

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

LATENCY_S = float(os.environ.get("FAKE_LATENCY_MS", "200")) / 1000
TTFT_S = float(os.environ.get("FAKE_TTFT_MS", "150")) / 1000
CHUNK_INTERVAL_S = float(os.environ.get("FAKE_CHUNK_INTERVAL_MS", "20")) / 1000
CHUNKS = int(os.environ.get("FAKE_CHUNKS", "20"))
PROMPT_TOKENS = 120
TOKENS_PER_CHUNK = 3
CHUNK_TEXT = "压测输出文本。"


def _usage() -> dict[str, object]:
    completion = CHUNKS * TOKENS_PER_CHUNK
    return {
        "prompt_tokens": PROMPT_TOKENS,
        "completion_tokens": completion,
        "total_tokens": PROMPT_TOKENS + completion,
        "prompt_tokens_details": {"cached_tokens": 64},
        "completion_tokens_details": {"reasoning_tokens": 0},
    }


async def chat(request: Request) -> Response:
    body = await request.json()
    model = str(body.get("model", "fake"))
    call_id = f"chatcmpl-{uuid.uuid4().hex}"  # 每次唯一：LiteLLM SpendLogs 以它为主键
    created = int(time.time())
    if not body.get("stream"):
        await asyncio.sleep(LATENCY_S)
        payload = {
            "id": call_id,
            "object": "chat.completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": CHUNK_TEXT * CHUNKS},
                    "finish_reason": "stop",
                }
            ],
            "usage": _usage(),
        }
        return Response(json.dumps(payload, ensure_ascii=False), media_type="application/json")

    head = {"id": call_id, "object": "chat.completion.chunk", "created": created, "model": model}

    def frame(extra: dict[str, object]) -> bytes:
        return b"data: " + json.dumps({**head, **extra}, ensure_ascii=False).encode() + b"\n\n"

    async def gen() -> AsyncIterator[bytes]:
        await asyncio.sleep(TTFT_S)
        for i in range(CHUNKS):
            if i:
                await asyncio.sleep(CHUNK_INTERVAL_S)
            delta = {"content": CHUNK_TEXT} if i else {"role": "assistant", "content": CHUNK_TEXT}
            yield frame({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]})
        yield frame({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        yield frame({"choices": [], "usage": _usage()})
        yield b"data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


async def models(request: Request) -> Response:
    return Response('{"object":"list","data":[]}', media_type="application/json")


app = Starlette(
    routes=[
        Route("/v1/chat/completions", chat, methods=["POST"]),
        Route("/chat/completions", chat, methods=["POST"]),
        Route("/v1/models", models),
    ]
)
