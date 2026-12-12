"""假上游：OpenAI 兼容的 /v1/chat/completions，慢速流式输出并在末尾带 usage。

用户消息包含 BANNED 时，在第 3 句插入违规文本，供截断测试使用。
"""

import asyncio
import json
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
SENTENCES = [f"这是第{i}句。" for i in range(1, 11)]
DELAY = 0.2


def _sentences(prompt: str) -> list[str]:
    out = list(SENTENCES)
    if "BANNED" in prompt:
        out[2] = "这里出现BANNED违规内容。"
    return out


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    prompt = json.dumps(body.get("messages", []), ensure_ascii=False)
    sentences = _sentences(prompt)
    usage = {"prompt_tokens": 50, "completion_tokens": 10 * len(sentences), "total_tokens": 50 + 10 * len(sentences),
             "prompt_tokens_details": {"cached_tokens": 20},
             "completion_tokens_details": {"reasoning_tokens": 7}}
    base = {"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion.chunk", "created": int(time.time()), "model": body["model"]}
    if not body.get("stream"):
        return JSONResponse({**base, "object": "chat.completion",
                             "choices": [{"index": 0, "message": {"role": "assistant", "content": "".join(sentences)},
                                          "finish_reason": "stop"}], "usage": usage})

    async def gen():
        for s in sentences:
            yield "data: " + json.dumps({**base, "choices": [{"index": 0, "delta": {"content": s}, "finish_reason": None}]}, ensure_ascii=False) + "\n\n"
            await asyncio.sleep(DELAY)
        yield "data: " + json.dumps({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}) + "\n\n"
        if (body.get("stream_options") or {}).get("include_usage"):
            yield "data: " + json.dumps({**base, "choices": [], "usage": usage}) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")
