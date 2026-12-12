"""网关压测负载生成器（方案 11.1：P1 必须出压测报告）。

两种负载模型：
- 闭环 ``--concurrency N``：N 个并发用户，收到响应立即发下一个。测吞吐上限。
- 开环 ``--rate R``：按固定到达率（泊松间隔）发请求，不因服务变慢而减速。测给定 QPS 下的时延，
  与生产流量的行为一致。在途请求超过 ``--max-inflight`` 时直接记为 ``client_overload``，
  说明被测系统已跟不上该到达率。

单个 Python 进程发几百 QPS 以上时客户端自身会成为瓶颈，用 ``--procs`` 拆到多个进程，
负载与统计在进程间均分、合并。流式请求另统计首字时延（TTFT）。

示例：
    python tools/loadtest/loadgen.py --url http://localhost:4000 --key sk-... \\
        --model fake-chat --concurrency 50 --duration 30 --warmup 5 --procs 2 --json out.json
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import math
import multiprocessing as mp
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import aiohttp


@dataclass
class Sample:
    started: float  # 相对压测开始的秒数
    latency_ms: float
    status: str  # "200" / "429" / "timeout" / "client_overload" ...
    ttft_ms: float | None = None


@dataclass
class Config:
    url: str
    keys: list[str]
    model: str
    stream: bool
    concurrency: int
    rate: float
    duration: float
    warmup: float
    max_inflight: int
    timeout: float
    prompt_chars: int
    max_tokens: int


@dataclass
class Result:
    samples: list[Sample] = field(default_factory=list)


def percentile(sorted_values: list[float], q: float) -> float:
    """最近秩法分位数；空列表返回 0。"""
    if not sorted_values:
        return 0.0
    rank = max(math.ceil(q * len(sorted_values)) - 1, 0)
    return sorted_values[min(rank, len(sorted_values) - 1)]


def summarize(samples: list[Sample], warmup: float, duration: float) -> dict[str, Any]:
    """只统计预热之后开始的请求。QPS 以成功请求数除以统计窗口长度。"""
    window = [s for s in samples if warmup <= s.started < warmup + duration]
    ok = [s for s in window if s.status == "200"]
    lat = sorted(s.latency_ms for s in ok)
    ttft = sorted(s.ttft_ms for s in ok if s.ttft_ms is not None)
    statuses = Counter(s.status for s in window)

    def dist(values: list[float]) -> dict[str, float]:
        return {
            "p50": round(percentile(values, 0.50), 1),
            "p90": round(percentile(values, 0.90), 1),
            "p99": round(percentile(values, 0.99), 1),
            "max": round(values[-1], 1) if values else 0.0,
        }

    out: dict[str, Any] = {
        "requests": len(window),
        "ok": len(ok),
        "qps": round(len(ok) / duration, 1) if duration > 0 else 0.0,
        "error_rate": round(1 - len(ok) / len(window), 4) if window else 0.0,
        "statuses": dict(sorted(statuses.items())),
        "latency_ms": dist(lat),
    }
    if ttft:
        out["ttft_ms"] = dist(ttft)
    return out


def _body(cfg: Config, i: int) -> dict[str, Any]:
    # 每个请求的提示词不同，避免命中任何响应缓存
    text = f"压测请求 {i}：" + "请简要回答。" * max(cfg.prompt_chars // 6, 1)
    body: dict[str, Any] = {
        "model": cfg.model,
        "messages": [{"role": "user", "content": text}],
        "max_tokens": cfg.max_tokens,
    }
    if cfg.stream:
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
    return body


async def _consume_stream(
    resp: aiohttp.ClientResponse, started: float, ttft_out: list[float]
) -> str:
    """读完 SSE 流。只有收到 ``[DONE]`` 且途中没有错误事件才算成功：HTTP 200 之后
    上游或网关仍可能在流里下发错误、或提前断开，这些都不能计入成功 QPS。"""
    async for raw in resp.content:
        line = raw.strip()
        if not line.startswith(b"data:"):
            continue
        if not ttft_out:
            ttft_out.append((time.perf_counter() - started) * 1000)
        data = line[5:].strip()
        if data == b"[DONE]":
            return "200"
        try:
            event = json.loads(data)
        except ValueError:
            return "stream_malformed"
        if isinstance(event, dict) and event.get("error"):
            return "stream_error"
    return "stream_incomplete"


async def _one(session: aiohttp.ClientSession, cfg: Config, i: int, t0: float, out: Result) -> None:
    started = time.perf_counter()
    headers = {"Authorization": f"Bearer {cfg.keys[i % len(cfg.keys)]}"}
    ttft: float | None = None
    try:
        async with session.post(
            f"{cfg.url}/v1/chat/completions", json=_body(cfg, i), headers=headers
        ) as resp:
            status = str(resp.status)
            if cfg.stream and resp.status == 200:
                first: list[float] = []
                status = await _consume_stream(resp, started, first)
                ttft = first[0] if first else None
            else:
                await resp.read()
    except TimeoutError:
        status = "timeout"
    except aiohttp.ClientError as exc:
        status = type(exc).__name__
    latency = (time.perf_counter() - started) * 1000
    out.samples.append(Sample(started - t0, latency, status, ttft if status == "200" else None))


async def _closed_loop(session: aiohttp.ClientSession, cfg: Config, seed: int, out: Result) -> None:
    t0 = time.perf_counter()
    end = t0 + cfg.warmup + cfg.duration
    counter = itertools.count(seed)

    async def user(u: int) -> None:
        while time.perf_counter() < end:
            await _one(session, cfg, next(counter), t0, out)

    await asyncio.gather(*(user(u) for u in range(cfg.concurrency)))


async def _open_loop(session: aiohttp.ClientSession, cfg: Config, seed: int, out: Result) -> None:
    rng = random.Random(seed)
    t0 = time.perf_counter()
    end = t0 + cfg.warmup + cfg.duration
    inflight: set[asyncio.Task[None]] = set()
    i = seed
    next_at = t0
    while next_at < end:
        delay = next_at - time.perf_counter()
        if delay > 0:
            await asyncio.sleep(delay)
        if len(inflight) >= cfg.max_inflight:
            out.samples.append(Sample(next_at - t0, 0.0, "client_overload"))
        else:
            task = asyncio.create_task(_one(session, cfg, i, t0, out))
            inflight.add(task)
            task.add_done_callback(inflight.discard)
        i += 1
        next_at += rng.expovariate(cfg.rate)
    if inflight:
        await asyncio.gather(*inflight)


async def _run(cfg: Config, seed: int) -> Result:
    out = Result()
    pool = cfg.concurrency if cfg.rate <= 0 else cfg.max_inflight
    # 不用 httpx：其连接池在单进程数十个以上并发连接时出现秒级长尾，会污染测量结果
    connector = aiohttp.TCPConnector(limit=pool, limit_per_host=pool, ttl_dns_cache=300)
    timeout = aiohttp.ClientTimeout(total=cfg.timeout)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        if cfg.rate > 0:
            await _open_loop(session, cfg, seed, out)
        else:
            await _closed_loop(session, cfg, seed, out)
    return out


def _worker(cfg: Config, seed: int, queue: mp.Queue) -> None:  # type: ignore[type-arg]
    result = asyncio.run(_run(cfg, seed))
    queue.put([(s.started, s.latency_ms, s.status, s.ttft_ms) for s in result.samples])


def run(cfg: Config, procs: int) -> list[Sample]:
    """把负载均分到 procs 个进程（各自独立事件循环与连接池），合并样本。"""
    if procs <= 1:
        return asyncio.run(_run(cfg, 0)).samples
    share = Config(
        **{
            **cfg.__dict__,
            "concurrency": max(cfg.concurrency // procs, 1),
            "rate": cfg.rate / procs,
            "max_inflight": max(cfg.max_inflight // procs, 1),
        }
    )
    ctx = mp.get_context("spawn")
    queue: mp.Queue = ctx.Queue()  # type: ignore[type-arg]
    workers = [ctx.Process(target=_worker, args=(share, p * 7919, queue)) for p in range(procs)]
    for w in workers:
        w.start()
    samples = [Sample(*row) for _ in workers for row in queue.get()]
    for w in workers:
        w.join()
    return samples


def run_cli(argv: list[str] | None = None) -> dict[str, Any]:
    """解析命令行参数并压测，返回结果记录（不打印）。"""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--url", required=True, help="网关地址，如 http://localhost:4000")
    p.add_argument("--key", action="append", default=[], help="令牌，可重复；请求轮流使用")
    p.add_argument("--key-file", help="每行一个令牌")
    p.add_argument("--model", required=True)
    p.add_argument("--stream", action="store_true")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--concurrency", type=int, default=0, help="闭环并发数")
    mode.add_argument("--rate", type=float, default=0.0, help="开环到达率（请求/秒）")
    p.add_argument("--duration", type=float, default=30, help="统计窗口（秒）")
    p.add_argument("--warmup", type=float, default=5, help="预热（秒），不计入统计")
    p.add_argument("--max-inflight", type=int, default=2000, help="开环模式在途上限")
    p.add_argument("--timeout", type=float, default=60)
    p.add_argument("--prompt-chars", type=int, default=200)
    p.add_argument("--max-tokens", type=int, default=64)
    p.add_argument("--procs", type=int, default=1, help="负载进程数")
    p.add_argument("--label", default="", help="写入结果的场景名")
    p.add_argument("--json", help="结果追加写入此 JSON Lines 文件")
    args = p.parse_args(argv)

    keys = list(args.key)
    if args.key_file:
        with open(args.key_file, encoding="utf-8") as f:
            keys += [line.strip() for line in f if line.strip()]
    if not keys:
        p.error("至少需要一个 --key 或 --key-file")

    cfg = Config(
        url=args.url,
        keys=keys,
        model=args.model,
        stream=args.stream,
        concurrency=args.concurrency,
        rate=args.rate,
        duration=args.duration,
        warmup=args.warmup,
        max_inflight=args.max_inflight,
        timeout=args.timeout,
        prompt_chars=args.prompt_chars,
        max_tokens=args.max_tokens,
    )
    summary = summarize(run(cfg, args.procs), cfg.warmup, cfg.duration)
    record = {
        "label": args.label,
        "mode": f"rate={cfg.rate:g}" if cfg.rate > 0 else f"concurrency={cfg.concurrency}",
        "stream": cfg.stream,
        "procs": args.procs,
        **summary,
    }
    if args.json:
        with open(args.json, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def main(argv: list[str] | None = None) -> int:
    print(json.dumps(run_cli(argv), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
