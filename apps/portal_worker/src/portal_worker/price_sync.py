"""把最新已发布的价目表同步为 Valkey 售价快照（方案 5.6：发布后 worker 同步至 Valkey 价目快照）。

门户库是权威：每轮读最新版本号，Valkey 的 current 不同就重新编译并发布。Valkey 被清空、
主从切换丢了写入，下一轮都会自动补回。版本内容不可变，所以同一版本重复发布结果一致。
"""

import asyncio
import contextlib
import logging

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts.price_snapshot import PriceSnapshot, current_version, publish
from gw_domain.price_book import PriceBook

logger = logging.getLogger("portal_worker.price_sync")

_LATEST = text("SELECT version, content FROM price_book ORDER BY version DESC LIMIT 1")


async def sync_once(engine: AsyncEngine, valkey: "redis.Redis") -> int | None:
    """确保 Valkey 快照是最新版本，返回本轮发布的版本号；已是最新或尚无价目表时返回 None。"""
    async with engine.connect() as conn:
        row = (await conn.execute(_LATEST)).mappings().first()
    if row is None or await current_version(valkey) == row["version"]:
        return None
    book = PriceBook.parse(row["content"])
    await publish(valkey, PriceSnapshot(version=row["version"], sell=book.sell_snapshot()))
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
