"""本机中文句向量服务。使用本机句向量计算双塔语义重排。"""

import hmac
import json
import math
import os
import subprocess
import uuid
from pathlib import Path
from typing import Annotated, Any, Literal

import uvicorn
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
Text = Annotated[str, Field(min_length=1, max_length=512)]


class Query(BaseModel):
    model: Literal["zh-hans"]
    input: Text | list[Text] = Field(union_mode="left_to_right")


def encode(values: list[str]) -> list[list[float]]:
    if not 1 <= len(values) <= 16:
        raise HTTPException(422, "仅支持每批 1 至 16 条文本")
    try:
        run = subprocess.run(
            [os.environ["LOCAL_VECTOR_BINARY"]],
            input=json.dumps(values).encode(),
            capture_output=True,
            timeout=4,
            check=True,
        )
        vectors: list[list[float]] = json.loads(run.stdout)
        if len(vectors) != len(values) or any(len(v) != 640 for v in vectors):
            raise ValueError
        return vectors
    except (ValueError, OSError, subprocess.SubprocessError):
        raise HTTPException(503, "本机中文句向量不可用") from None


@app.get("/health")
def ready() -> dict[str, int]:
    return {"dimensions": len(encode(["就绪"])[0])}


@app.post("/v1/embeddings")
def embeddings(query: Query, authorization: Annotated[str, Header()] = "") -> dict[str, Any]:
    authorize(authorization)
    vectors = encode([query.input] if isinstance(query.input, str) else query.input)
    return {
        "object": "list",
        "model": query.model,
        "data": [
            {"index": i, "object": "embedding", "embedding": v} for i, v in enumerate(vectors)
        ],
    }


def authorize(authorization: str) -> None:
    key = os.environ["LOCAL_VECTOR_KEY"]
    if not key or not hmac.compare_digest(authorization.encode(), f"Bearer {key}".encode()):
        raise HTTPException(401)


class Ranking(BaseModel):
    model: Literal["zh-cosine"]
    query: Text
    documents: list[Text] = Field(min_length=1, max_length=15)
    top_n: int | None = Field(default=None, ge=1)


def similarity(a: list[float], b: list[float]) -> float:
    divisor = math.hypot(*a) * math.hypot(*b)
    if not divisor or not math.isfinite(divisor):
        raise HTTPException(422, "文本无法生成有效向量")
    return min(1.0, max(-1.0, math.fsum(x * y for x, y in zip(a, b, strict=True)) / divisor))


@app.post("/v1/rerank")
def rerank(request: Ranking, authorization: Annotated[str, Header()] = "") -> dict[str, Any]:
    authorize(authorization)
    question, *documents = encode([request.query, *request.documents])
    ranked = sorted(
        ((i, similarity(question, doc)) for i, doc in enumerate(documents)),
        key=lambda item: -item[1],
    )
    return {
        "id": str(uuid.uuid4()),
        "model": request.model,
        "results": [
            {"index": i, "relevance_score": score, "document": {"text": request.documents[i]}}
            for i, score in ranked[: request.top_n]
        ],
    }


if __name__ == "__main__":
    os.umask(0o077)
    Path(os.environ["LOCAL_VECTOR_BINARY"]).resolve(strict=True)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ["E2E_VECTOR_PORT"]),
        access_log=False,
        limit_concurrency=16,
    )
