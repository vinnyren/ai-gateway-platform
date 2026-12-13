"""压测套件：准备令牌 → 按场景表逐个压测 → 多副本限流检查 → 事件流积压，结果输出为 JSON Lines。

本地与集群内（deploy/k8s/loadtest）共用同一个入口。每行输出一个 JSON 对象，``kind`` 字段区分
``scenario`` / ``ratelimit`` / ``backlog``，便于从 Job 日志中收集。

场景表是 JSON 数组，每项 ``{"label": ..., "args": [loadgen 参数...]}``，参数不含 --url、
--key、--model（由套件填入），见 deploy/k8s/loadtest/scenarios.json。

压测必须对着**独立部署的压测 release** 跑：插件会把结算事件与调用内容写入事件流，worker 会把它们
写进 ClickHouse 与对象存储，对着生产 release 会污染成本报表与内容留存。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from typing import Any

import aiohttp
from loadgen import run_cli
from ratelimit_check import check as ratelimit
from ratelimit_check import verdict
from setup_litellm import MODEL, provision

STREAMS = ("usage_events", "content_events")


def emit(record: dict[str, Any]) -> None:
    print(json.dumps(record, ensure_ascii=False), flush=True)


async def wait_model_ready(url: str, key: str, wait_s: float, streak_needed: int = 30) -> None:
    """渠道写入 DB 后，各副本要等下一次 DB 同步才加载；等到连续多次都能成功调用为止。

    K8s Service 按**连接**选后端，所以每次探测都用新连接（force_close），连续成功的请求才会
    随机落到各个副本上：4 个副本时连续 30 次都漏掉某个副本的概率约 0.07%。
    """
    body = {"model": MODEL, "messages": [{"role": "user", "content": "ready?"}], "max_tokens": 1}
    deadline = time.monotonic() + wait_s
    streak = 0
    connector = aiohttp.TCPConnector(force_close=True)
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        while time.monotonic() < deadline:
            try:
                async with session.post(
                    f"{url}/v1/chat/completions",
                    json=body,
                    headers={"Authorization": f"Bearer {key}"},
                ) as resp:
                    await resp.read()
                    streak = streak + 1 if resp.status == 200 else 0
            except (aiohttp.ClientError, TimeoutError):
                streak = 0
            if streak >= streak_needed:
                return
            await asyncio.sleep(0.1 if streak else 2)
    raise TimeoutError(f"{MODEL} 在 {wait_s}s 内未在所有副本就绪")


async def stream_backlog(valkey_url: str, drain_timeout: float) -> list[dict[str, Any]]:
    """压测一结束就调用：先同时快照各事件流消费组的积压，再从这一刻起计各组清零耗时。

    清零耗时反映 worker 能否跟上压测期间的事件速率；对未清零的组报告超时时的积压。
    """
    from gw_contracts.valkey import connect  # 单实例或 Sentinel 地址（压测 Job 用 LiteLLM 镜像）

    client = connect(valkey_url, decode_responses=True)
    out: list[dict[str, Any]] = []
    try:
        start = time.monotonic()
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        for stream in STREAMS:
            if not await client.exists(stream):
                continue
            infos = await client.xinfo_groups(stream)
            if not infos:  # 没有消费者（worker 未部署）：只报长度
                out.append({"stream": stream, "group": None, "length": await client.xlen(stream)})
            for g in infos:
                groups[(stream, g["name"])] = {
                    "stream": stream,
                    "group": g["name"],
                    "lag_at_end_of_load": g.get("lag"),
                    "pending_at_end_of_load": g["pending"],
                }
        pending = set(groups)
        while pending:
            elapsed = time.monotonic() - start
            for stream in {name for name, _ in pending}:
                for g in await client.xinfo_groups(stream):
                    key = (stream, g["name"])
                    if key not in pending:
                        continue
                    row = groups[key]
                    row["lag_now"], row["pending_now"] = g.get("lag"), g["pending"]
                    # 内容流确认后即删除消息，lag 可能无法计算（None），此时只看 pending
                    if not g.get("lag") and g["pending"] == 0:
                        row["drained_after_s"] = round(elapsed, 1)
                        pending.discard(key)
            if pending and elapsed > drain_timeout:
                for key in pending:
                    groups[key]["drained_after_s"] = None
                break
            if pending:
                await asyncio.sleep(1)
        out += list(groups.values())
    finally:
        await client.aclose()
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--url", required=True, help="LiteLLM 地址（集群内为 Service）")
    p.add_argument("--upstream", required=True, help="假上游地址，含 /v1，LiteLLM 可达")
    p.add_argument("--scenarios", required=True, help="场景表 JSON 文件")
    p.add_argument("--teams", type=int, default=8)
    p.add_argument("--keys", type=int, default=200)
    p.add_argument("--ratelimit-rpm", type=int, default=120, help="0 表示跳过限流检查")
    p.add_argument("--ratelimit-keys", type=int, default=10)
    p.add_argument("--valkey-url", default="", help="插件事件流所在 Valkey；为空跳过积压检查")
    p.add_argument("--drain-timeout", type=float, default=300)
    args = p.parse_args(argv)
    master_key = os.environ["LITELLM_MASTER_KEY"]

    with open(args.scenarios, encoding="utf-8") as f:
        scenarios = json.load(f)

    keys = asyncio.run(
        provision(args.url, master_key, args.upstream, teams=args.teams, keys=args.keys)
    )
    asyncio.run(wait_model_ready(args.url, keys[0], wait_s=300))
    with tempfile.NamedTemporaryFile("w", suffix=".keys", delete=False) as kf:
        kf.write("\n".join(keys) + "\n")

    failed = False
    for sc in scenarios:
        record = run_cli(
            [
                "--url", args.url, "--key-file", kf.name, "--model", MODEL,
                "--label", sc["label"], *map(str, sc["args"]),
            ]
        )  # fmt: skip
        emit({"kind": "scenario", **record})

    # 紧接着压测结束快照积压（限流检查会再产生少量事件，也会给 worker 留出消化时间）
    if args.valkey_url:
        for row in asyncio.run(stream_backlog(args.valkey_url, args.drain_timeout)):
            emit({"kind": "backlog", **row})

    if args.ratelimit_rpm:
        rl_keys = asyncio.run(
            provision(
                args.url, master_key, args.upstream,
                teams=2, keys=args.ratelimit_keys, rpm=args.ratelimit_rpm,
            )
        )  # fmt: skip
        # 渠道已在前面就绪；新令牌由各副本按需从 DB 读取，无需等待
        results = asyncio.run(ratelimit([args.url], rl_keys, MODEL, args.ratelimit_rpm, 2.0, 100))
        passed, report = verdict(results, args.ratelimit_rpm, 0.1)
        failed |= not passed
        emit({"kind": "ratelimit", "passed": passed, **report})

    os.unlink(kf.name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
