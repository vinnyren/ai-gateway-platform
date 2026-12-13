"""多副本限流一致性检查（PoC 假设 #5：多副本下 LiteLLM 的 RPM 计数一致）。

每个令牌预先设好 RPM 上限 R（setup_litellm.py --rpm R）。本脚本在一分钟内对每个令牌发
``R * --factor`` 个请求，轮流打到各个 LiteLLM 副本，统计每个令牌的成功数：

- 成功数 > R × (1 + 容差)：副本之间计数未共享或同步滞后，多放行了请求，判失败
- 成功数 < R × (1 − 容差)：误拒，判失败
- 非 200/429 的状态一律判失败

    python tools/loadtest/ratelimit_check.py --url http://a:4000 --url http://b:4000 \\
        --key-file keys.txt --model fake-chat --rpm 30
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter

import aiohttp


async def _send(session: aiohttp.ClientSession, url: str, key: str, model: str, i: int) -> str:
    body = {"model": model, "messages": [{"role": "user", "content": f"限流检查 {i}"}]}
    try:
        async with session.post(
            f"{url}/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"}
        ) as resp:
            await resp.read()
            return str(resp.status)
    except (aiohttp.ClientError, TimeoutError) as exc:
        return type(exc).__name__


async def check(
    urls: list[str], keys: list[str], model: str, rpm: int, factor: float, concurrency: int
) -> dict[str, Counter[str]]:
    """每个令牌发 rpm*factor 个请求，副本轮询；返回每个令牌的状态计数。"""
    per_key = int(rpm * factor)
    sem = asyncio.Semaphore(concurrency)
    results: dict[str, Counter[str]] = {k: Counter() for k in keys}
    timeout = aiohttp.ClientTimeout(total=60)
    connector = aiohttp.TCPConnector(limit=concurrency)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:

        async def one(key: str, i: int) -> None:
            async with sem:
                status = await _send(session, urls[i % len(urls)], key, model, i)
            results[key][status] += 1

        # 令牌交错发送，使每个令牌的请求都分布在整个检查过程中、落在所有副本上
        await asyncio.gather(*(one(key, i) for i in range(per_key) for key in keys))
    return results


def verdict(
    results: dict[str, Counter[str]], rpm: int, tolerance: float
) -> tuple[bool, dict[str, object]]:
    ok_counts = [c["200"] for c in results.values()]
    unexpected: Counter[str] = Counter()
    for c in results.values():
        for status, n in c.items():
            if status not in ("200", "429"):
                unexpected[status] += n
    over = [n for n in ok_counts if n > rpm * (1 + tolerance)]
    under = [n for n in ok_counts if n < rpm * (1 - tolerance)]
    report: dict[str, object] = {
        "keys": len(ok_counts),
        "rpm_limit": rpm,
        "ok_min": min(ok_counts),
        "ok_max": max(ok_counts),
        "ok_total": sum(ok_counts),
        "over_limit_keys": len(over),
        "under_limit_keys": len(under),
        "unexpected_statuses": dict(unexpected),
    }
    return not over and not under and not unexpected, report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--url", action="append", required=True, help="LiteLLM 副本地址，可重复")
    p.add_argument("--key-file", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--rpm", type=int, required=True, help="令牌的 RPM 上限（与 setup 一致）")
    p.add_argument("--factor", type=float, default=2.0, help="每个令牌发送上限的几倍请求")
    p.add_argument("--tolerance", type=float, default=0.1)
    p.add_argument("--concurrency", type=int, default=50)
    args = p.parse_args(argv)
    with open(args.key_file, encoding="utf-8") as f:
        keys = [line.strip() for line in f if line.strip()]
    results = asyncio.run(
        check(args.url, keys, args.model, args.rpm, args.factor, args.concurrency)
    )
    passed, report = verdict(results, args.rpm, args.tolerance)
    print(json.dumps({"passed": passed, "replicas": len(args.url), **report}, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
