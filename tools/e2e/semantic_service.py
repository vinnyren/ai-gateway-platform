"""仅本机提供 OpenAI 格式的离线中文句向量和可计数的文本统计上游。"""

import json
import os
import subprocess
import time
import uuid
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
counts = {"embeddings": 0, "generations": 0}


@app.get("/counts")
def stats() -> dict[str, int]:
    return counts


@app.post("/v1/embeddings")
def embeddings(data: dict[str, Any]) -> dict[str, Any]:
    texts = data["input"]
    if isinstance(texts, str):
        texts = [texts]
    if not texts or len(texts) > 16 or not all(isinstance(s, str) and len(s) < 512 for s in texts):
        raise HTTPException(422)
    result = subprocess.run(
        [os.environ["E2E_VECTOR_BINARY"]],
        input=json.dumps(texts).encode(),
        capture_output=True,
        timeout=5,
        check=True,
    )
    vectors = json.loads(result.stdout)
    counts["embeddings"] += len(vectors)
    return {
        "object": "list",
        "model": data["model"],
        "usage": {"prompt_tokens": len(texts), "total_tokens": len(texts)},
        "data": [
            {"index": i, "object": "embedding", "embedding": vector}
            for i, vector in enumerate(vectors)
        ],
    }


@app.post("/v1/chat/completions")
def statistics(data: dict[str, Any]) -> dict[str, Any]:
    # 不替代生成模型验收。按每次真实到达的文本计算字数和去重字数，用唯一 ID 校验复用。
    text = data["messages"][0]["content"]
    message = f"共 {len(text)} 个字符，其中 {len(set(text))} 个不同字符。"
    counts["generations"] += 1
    return {
        "object": "chat.completion",
        "model": data["model"],
        "created": int(time.time()),
        "id": "lab-" + uuid.uuid4().hex,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": message},
            }
        ],
        "usage": {
            "prompt_tokens": len(text),
            "completion_tokens": len(message),
            "total_tokens": len(text) + len(message),
        },
    }


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ["E2E_VECTOR_PORT"]), access_log=False)
