"""插件钩子微基准（PoC 假设 #7：插件附加时延 P99 < 3 ms，不含内容安全）。

直接调用 gateway_ext 的钩子，结算事件与内容真实写入 Valkey Stream，统计单次耗时分位数：
- pre-call 钩子：在请求路径上，直接计入用户可见时延
- 成功回调（构建结算事件与内容记录 + 两次 XADD）：响应返回之后执行，不计入时延，但占用 CPU

    uv run python tools/loadtest/bench_hooks.py --valkey-url redis://localhost:6379/15 -n 5000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import redis.asyncio as redis
from loadgen import percentile

from gateway_ext.hooks import GatewayHooks
from gateway_ext.publisher import ContentPublisher, UsagePublisher

KEY_META = {
    "kind": "internal",
    "token_id": "00000000-0000-0000-0000-000000000001",
    "department_id": "00000000-0000-0000-0000-000000000002",
    "employee_id": "00000000-0000-0000-0000-000000000003",
    "project_id": None,
}


def _callback_kwargs(i: int, prompt_chars: int) -> dict[str, Any]:
    """形状同 LiteLLM 1.113.3 成功回调的 kwargs（见 packages/gateway_ext/tests）。"""
    return {
        "litellm_call_id": f"call-{i}",
        "litellm_params": {"metadata": {}},
        "standard_logging_object": {
            "id": f"chatcmpl-{i}",
            "model_group": "fake-chat",
            "model_id": "chan-1",
            "status": "success",
            "endTime": time.time(),
            "response_cost": 0.00042,
            "messages": [{"role": "user", "content": "问" * prompt_chars}],
            "response": {"choices": [{"message": {"content": "答" * 200}}]},
            "metadata": {
                "user_api_key_auth_metadata": KEY_META,
                "usage_object": {
                    "prompt_tokens": 120,
                    "completion_tokens": 60,
                    "prompt_tokens_details": {"cached_tokens": 64},
                },
            },
        },
    }


def _dist(values: list[float]) -> dict[str, float]:
    values.sort()
    return {q: round(percentile(values, p), 3) for q, p in (("p50", 0.5), ("p99", 0.99))} | {
        "max": round(values[-1], 3)
    }


async def run(valkey_url: str, n: int, prompt_chars: int) -> dict[str, Any]:
    client = redis.from_url(valkey_url)
    usage_stream, content_stream = "bench:usage_events", "bench:content_events"
    hooks = GatewayHooks(
        publisher=UsagePublisher(client, stream=usage_stream),
        content_publisher=ContentPublisher(client, stream=content_stream),
    )
    auth = SimpleNamespace(metadata=KEY_META, team_metadata={"retain_content": True})
    pre: list[float] = []
    post: list[float] = []
    try:
        for i in range(n):
            data = {"model": "fake-chat", "messages": [], "metadata": {}}
            t0 = time.perf_counter()
            await hooks.async_pre_call_hook(auth, None, data, "acompletion")
            pre.append((time.perf_counter() - t0) * 1000)
            kwargs = _callback_kwargs(i, prompt_chars)
            t0 = time.perf_counter()
            await hooks.async_log_success_event(kwargs, None, None, None)
            post.append((time.perf_counter() - t0) * 1000)
        written = await client.xlen(usage_stream), await client.xlen(content_stream)
    finally:
        await client.delete(usage_stream, content_stream)
        await client.aclose()
    if written != (n, n):
        raise RuntimeError(f"写入的事件数不符：{written}，应为 ({n}, {n})")
    return {"n": n, "pre_call_ms": _dist(pre), "success_callback_ms": _dist(post)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--valkey-url", default="redis://localhost:6379/15")
    p.add_argument("-n", type=int, default=5000)
    p.add_argument("--prompt-chars", type=int, default=2000)
    args = p.parse_args()
    print(json.dumps(asyncio.run(run(args.valkey_url, args.n, args.prompt_chars))))


if __name__ == "__main__":
    main()
