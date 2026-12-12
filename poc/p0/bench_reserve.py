"""PoC #7/#8：预扣脚本在 Valkey 上的并发正确性与时延。

用法：python bench_reserve.py [redis_url]
"""

import asyncio
import statistics
import sys
import time
import uuid
from pathlib import Path

import redis.asyncio as redis

HERE = Path(__file__).parent
URL = sys.argv[1] if len(sys.argv) > 1 else "redis://localhost:6379/0"


async def main() -> None:
    r = redis.Redis(connection_pool=redis.BlockingConnectionPool.from_url(URL, max_connections=200))
    info = await r.info("server")
    print("server:", info.get("server_name", "redis"), info.get("valkey_version") or info.get("redis_version"))
    reserve = r.register_script((HERE / "reserve.lua").read_text())
    settle = r.register_script((HERE / "settle.lua").read_text())
    acct = f"acct:{uuid.uuid4().hex}"

    # 1. 并发不超卖：余额 1000，1000 个并发预扣各 3 → 恰好 333 个成功，余 1
    await r.hset(acct, mapping={"avail": 1000, "credit": 0})
    results = await asyncio.gather(*(reserve(keys=[acct, f"hold:{uuid.uuid4().hex}"], args=[3, 600]) for _ in range(1000)))
    ok = sum(1 for x in results if x == 1)
    avail = int(await r.hget(acct, "avail"))
    print(f"并发预扣：成功 {ok}（期望 333），余额 {avail}（期望 1）", "PASS" if (ok, avail) == (333, 1) else "FAIL")

    # 2. 幂等：同一 call_id 预扣两次只扣一次
    await r.hset(acct, mapping={"avail": 100})
    hold = f"hold:{uuid.uuid4().hex}"
    await reserve(keys=[acct, hold], args=[10, 600])
    await reserve(keys=[acct, hold], args=[10, 600])
    idem = int(await r.hget(acct, "avail"))
    print(f"预扣幂等：余额 {idem}（期望 90）", "PASS" if idem == 90 else "FAIL")

    # 3. 结算退差：预扣 10、实际 4 → 余额回到 96；重复结算返回 -1 且不再变动
    s1 = await settle(keys=[acct, hold], args=[4])
    s2 = await settle(keys=[acct, hold], args=[4])
    after = int(await r.hget(acct, "avail"))
    print(f"结算退差：余额 {after}（期望 96），重复结算返回 {s2}（期望 -1）", "PASS" if (s1, s2, after) == (1, -1, 96) else "FAIL")

    # 4. 授信：余额 0、授信 50 → 可预扣 50，余额变 -50
    await r.hset(acct, mapping={"avail": 0, "credit": 50})
    c1 = await reserve(keys=[acct, f"hold:{uuid.uuid4().hex}"], args=[50, 600])
    c2 = await reserve(keys=[acct, f"hold:{uuid.uuid4().hex}"], args=[1, 600])
    print(f"授信额度：第一笔 {c1}、第二笔 {c2}（期望 1、0）", "PASS" if (c1, c2) == (1, 0) else "FAIL")

    # 5. 时延：200 并发、共 20000 次 预扣+结算，统计单次预扣耗时
    await r.hset(acct, mapping={"avail": 10**15, "credit": 0})
    lat: list[float] = []

    async def one() -> None:
        h = f"hold:{uuid.uuid4().hex}"
        t0 = time.perf_counter()
        await reserve(keys=[acct, h], args=[1000, 600])
        lat.append((time.perf_counter() - t0) * 1000)
        await settle(keys=[acct, h], args=[700])

    sem = asyncio.Semaphore(200)

    async def bounded() -> None:
        async with sem:
            await one()

    t0 = time.perf_counter()
    await asyncio.gather(*(bounded() for _ in range(20000)))
    wall = time.perf_counter() - t0
    lat.sort()
    p = lambda q: lat[int(len(lat) * q) - 1]  # noqa: E731
    print(f"预扣时延（200 并发）：p50 {p(0.5):.2f}ms p99 {p(0.99):.2f}ms max {lat[-1]:.2f}ms；吞吐 {20000 / wall:.0f} 次预扣+结算/秒")

    # 6. 单连接串行（≈ 无排队时的单次往返）
    lat.clear()
    for _ in range(2000):
        await one()
    lat.sort()
    print(f"预扣时延（串行）：p50 {p(0.5):.3f}ms p99 {p(0.99):.3f}ms")
    await r.aclose()


asyncio.run(main())
