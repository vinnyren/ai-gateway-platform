"""发布前仅对服务端允许的兼容接口发送固定合成样本，无自定义提示词、请求头或跳转。"""

import asyncio
import io
import json
import math
import os
import time
import wave
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel

from gw_domain.pricing import PriceRule, Usage, compute_amount
from portal_api.models import Channel


class TrialResult(BaseModel):
    ok: bool
    summary: str
    duration_ms: int
    estimated_micros: int | None
    checked_at: datetime


def _request(c: Channel, model: str) -> tuple[str, dict[str, Any]]:
    if c.model_kind.mode == "image_generation":
        return "images/generations", {
            "model": model,
            "prompt": "A single blue square on white.",
            "n": 1,
        }
    if c.model_kind.mode == "audio_transcription":
        return "audio/transcriptions", {"model": model, "response_format": "json"}
    if c.model_kind.mode == "embedding":
        return "embeddings", {"model": model, "input": ["a", "b"], "dimensions": c.dimensions}
    if c.model_kind.mode == "rerank":
        return "rerank", {"model": model, "query": "a", "documents": ["b", "a"], "top_n": 2}
    return "chat/completions", {
        "model": model,
        "stream": True,
        "max_tokens": 64,
        "messages": [{"role": "user", "content": "Call ping with no arguments"}],
        "tools": [
            {
                "type": "function",
                "function": {"name": "ping", "parameters": {"type": "object", "properties": {}}},
            }
        ],
        "tool_choice": {"type": "function", "function": {"name": "ping"}},
    }


def _check(c: Channel, data: bytes, model: str) -> tuple[str, Usage]:
    if c.model_kind.mode == "chat":
        name = arguments = ""
        done = False
        for line in data.decode().splitlines():
            if not line.startswith("data:"):
                continue
            text = line[5:].strip()
            if text == "[DONE]":
                done = True
                break
            chunk = json.loads(text)
            if chunk.get("model", model) != model:
                raise ValueError
            for choice in chunk["choices"]:
                for tool in choice["delta"].get("tool_calls", []):
                    fn = tool["function"]
                    name += fn.get("name", "")
                    arguments += fn.get("arguments", "")
        if not done or name != "ping" or json.loads(arguments) != {}:
            raise ValueError
        return "流式结束标记完整，工具 ping 参数通过", Usage(input_tokens=64, output_tokens=64)
    result = json.loads(data)
    if result.get("model", model) != model:
        raise ValueError
    if c.model_kind.mode == "image_generation":
        images = result.get("data")
        if (
            not isinstance(images, list)
            or len(images) != 1
            or not (images[0].get("url") or images[0].get("b64_json"))
        ):
            raise ValueError
        return "成功生成 1 张图片，按张计量", Usage(input_tokens=1)
    if c.model_kind.mode == "audio_transcription":
        if not isinstance(result.get("text"), str):
            raise ValueError
        return "1 秒合成静音样本转写完成，按秒计量", Usage(input_tokens=1)
    embedding = c.model_kind.mode == "embedding"
    rows = result["data" if embedding else "results"]
    indices = [r["index"] for r in rows]
    if any(type(i) is not int for i in indices) or sorted(indices) != [0, 1]:
        raise ValueError
    if embedding:
        for r in rows:
            vector = r["embedding"]
            if (
                not isinstance(vector, list)
                or len(vector) != c.dimensions
                or not all(type(n) in (int, float) and math.isfinite(n) for n in vector)
            ):
                raise ValueError
        return f"2 条向量，均为 {c.dimensions} 维", Usage(input_tokens=2)
    if any(
        type(r.get("relevance_score")) not in (int, float)
        or not math.isfinite(r["relevance_score"])
        for r in rows
    ):
        raise ValueError
    return f"2 篇文档，原文索引 {indices[0]}、{indices[1]}，按次计费", Usage(input_tokens=4)


async def run_trial(
    channel: Channel,
    model: str,
    secret: str,
    rule: PriceRule,
    transport: httpx.AsyncBaseTransport | None = None,
) -> TrialResult:
    start = time.monotonic()
    amount = None
    base = (channel.base_url or "").rstrip("/")
    allowed = {
        s.strip().rstrip("/")
        for s in os.getenv("PORTAL_MODEL_TRIAL_BASES", "").split(",")
        if s.strip()
    }
    if not base or (transport is None and (base not in allowed or not base.startswith("https://"))):
        summary = "试跑地址未获服务端授权，请检查 PORTAL_MODEL_TRIAL_BASES"
    else:
        path, body = _request(channel, model)
        payload: dict[str, Any] = {"json": body}
        if path == "audio/transcriptions":
            buf = io.BytesIO()
            with wave.open(buf, "wb") as audio:
                audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                audio.writeframes(bytes(16000))
            payload = {"data": body, "files": {"file": ("sample.wav", buf.getvalue(), "audio/wav")}}
        try:
            async with (
                asyncio.timeout(min(10, channel.timeout_seconds or 10)),
                httpx.AsyncClient(
                    transport=transport, follow_redirects=False, trust_env=False, timeout=10
                ) as client,
                client.stream(
                    "POST",
                    f"{base}/{path}",
                    **payload,
                    headers={"Authorization": f"Bearer {secret}"},
                ) as response,
            ):
                response.raise_for_status()
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 4 * 1024 * 1024:
                        raise ValueError
                if channel.model_kind.mode == "chat" and not response.headers.get(
                    "content-type", ""
                ).startswith("text/event-stream"):
                    raise ValueError
                summary, usage = _check(channel, bytes(content), model)
                amount = int(compute_amount(rule, usage))
        except (TimeoutError, httpx.TimeoutException):
            summary = "上游试跑超时，请核查版本或回退"
        except httpx.HTTPStatusError as exc:
            summary = f"试跑失败，HTTP {exc.response.status_code}"
        except httpx.HTTPError:
            summary = "试跑连接失败，请检查连接与证书"
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            summary = "响应与模型契约不一致，请核对流式工具、维度、索引和模型版本"
    return TrialResult(
        ok=amount is not None,
        summary=summary,
        estimated_micros=amount,
        duration_ms=round((time.monotonic() - start) * 1000),
        checked_at=datetime.now(UTC),
    )
