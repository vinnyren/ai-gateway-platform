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
from gw_contracts.publication import CATALOG, PUBLICATION_KEY, Publication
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
        # Publication, retirement and traffic changes need not change the price version.
        # Read only the approved revision. Legacy/sample records are not release evidence.
        if await conn.scalar(text("SELECT to_regclass('catalog_release') IS NOT NULL")):
            visible = {
                r.model: Publication(audience=r.audience, rollout=r.rollout)
                for r in await conn.execute(
                    text("""
                    SELECT model, live->>'audience' AS audience,
                           (live->>'rollout')::int AS rollout
                    FROM catalog_release r
                    WHERE r.live IS NOT NULL AND NOT r.legacy AND r.model NOT LIKE 'exp/%'
                      AND (r.live#>>'{listing,hidden}')::boolean IS NOT TRUE
                      AND EXISTS (
                        SELECT 1 FROM channel c WHERE c.model=r.model AND c.status='active'
                          AND c.personal_connection_id IS NULL
                          AND c.compliance_level <> 'internal_experiment'
                          AND c.projected_at IS NOT NULL AND c.projection_error IS NULL
                          AND (c.secret_expires_at IS NULL OR c.secret_expires_at>now())
                      )
                """)
                )
            }
            # Four default worker cycles. Never keep authorizing from stale state indefinitely.
            await valkey.set(PUBLICATION_KEY, CATALOG.dump_json(visible), ex=60)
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
    # 目录和组合模型按配置周期刷新。两次刷新之间只检查价目主键，避免每秒遍历目录。
    loop = asyncio.get_running_loop()
    next_refresh = 0.0
    while not stop.is_set():
        try:
            refresh = loop.time() >= next_refresh
            if not refresh:
                async with engine.connect() as conn:
                    latest = await conn.scalar(text("SELECT max(version) FROM price_book"))
                refresh = latest is not None and latest != await current_version(valkey)
            if refresh:
                await sync_once(engine, valkey)
                next_refresh = loop.time() + interval
        except Exception:
            # 同步失败时网关继续用旧快照，下一轮重试；不能拖垮结算消费
            logger.exception("price snapshot sync failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=min(1.0, interval))
