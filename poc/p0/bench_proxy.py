"""PoC #7：经 LiteLLM proxy 的端到端压测，统计钩子内耗时与整体时延。

用法：python bench_proxy.py <key> <并发> <总请求数>
"""

import asyncio
import sys
import time

import httpx

KEY, CONC, TOTAL = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])


async def main() -> None:
    lat: list[float] = []
    errors = 0
    sem = asyncio.Semaphore(CONC)
    async with httpx.AsyncClient(base_url="http://localhost:4000", timeout=60, limits=httpx.Limits(max_connections=CONC)) as c:

        async def one(i: int) -> None:
            nonlocal errors
            async with sem:
                t0 = time.perf_counter()
                r = await c.post("/v1/chat/completions", headers={"Authorization": f"Bearer {KEY}"},
                                 json={"model": "fake-chat", "messages": [{"role": "user", "content": f"bench {i}"}]})
                lat.append((time.perf_counter() - t0) * 1000)
                if r.status_code != 200:
                    errors += 1

        t0 = time.perf_counter()
        await asyncio.gather(*(one(i) for i in range(TOTAL)))
        wall = time.perf_counter() - t0
    lat.sort()
    q = lambda x: lat[int(len(lat) * x) - 1]  # noqa: E731
    print(f"端到端：p50 {q(0.5):.1f}ms p99 {q(0.99):.1f}ms；QPS {TOTAL / wall:.0f}；错误 {errors}")


asyncio.run(main())
