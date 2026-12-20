"""把最新已发布的价目表同步为 Valkey 售价快照（方案 5.6：发布后 worker 同步至 Valkey 价目快照）。

门户库是权威：每轮读最新版本号，Valkey 的 current 不同就重新编译并发布。Valkey 被清空、
主从切换丢了写入，下一轮都会自动补回。版本内容不可变，所以同一版本重复发布结果一致。
"""

import asyncio
import contextlib
import json
import logging
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.bundles import BUNDLE_KEY
from gw_contracts.price_snapshot import PriceSnapshot, current_version, publish
from gw_domain.price_book import PriceBook

logger = logging.getLogger("portal_worker.price_sync")

_LATEST = text("SELECT version, content FROM price_book ORDER BY version DESC LIMIT 1")


def _sell(content: dict[str, Any]) -> dict[str, Any]:
    return {**PriceBook.parse(content).sell_snapshot(), "points": content.get("points", {})}


async def sync_once(engine: AsyncEngine, valkey: "redis.Redis") -> int | None:
    """确保 Valkey 快照是最新版本，返回本轮发布的版本号；已是最新或尚无价目表时返回 None。"""
    async with engine.connect() as conn:
        row = (await conn.execute(_LATEST)).mappings().first()
        if row is None:
            return None
        if await conn.scalar(text("SELECT to_regclass('bundle_manifest') IS NOT NULL")):
            bundles = {
                r.model: r.config
                for r in await conn.execute(text("SELECT model,config FROM bundle_manifest"))
            }
            await valkey.set(BUNDLE_KEY, json.dumps(bundles))
        if await current_version(valkey) == row["version"]:
            from gw_contracts.price_snapshot import load

            prior = await load(valkey, row["version"])
            if prior and "points" in prior.sell:
                return None
        window = None
        if await conn.scalar(text("SELECT to_regclass('price_release') IS NOT NULL")):
            rollout = (
                await conn.execute(
                    text("""
               SELECT r.*,b.content FROM price_release r JOIN price_book b ON b.version=r.base
               WHERE r.version=:version
            """),
                    {"version": row["version"]},
                )
            ).first()
            if rollout:
                window = {
                    "base": rollout.base,
                    "sell": _sell(rollout.content),
                    "orgs": [str(org) for org in rollout.orgs],
                    "starts": int(rollout.starts.timestamp() * 1000),
                    "ends": int(rollout.ends.timestamp() * 1000) if rollout.ends else None,
                }
    await publish(
        valkey, PriceSnapshot(version=row["version"], sell=_sell(row["content"]), window=window)
    )
    logger.info("price snapshot published: version %s", row["version"])
    return int(row["version"])


async def run_periodic(
    engine: AsyncEngine, valkey: "redis.Redis", stop: asyncio.Event, *, interval: float
) -> None:
    while not stop.is_set():
        try:
            await sync_once(engine, valkey)
        except Exception:
            # 同步失败时网关继续用旧快照，下一轮重试；不能拖垮结算消费
            logger.exception("price snapshot sync failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=interval)
