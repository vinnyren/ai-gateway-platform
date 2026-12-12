"""portal_worker 入口。

python -m portal_worker run                 # 消费结算事件写 ClickHouse；消费内容加密写对象存储
python -m portal_worker migrate-clickhouse  # 执行 ClickHouse schema 迁移
"""

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from typing import Any

import redis.asyncio as redis
from sqlalchemy.ext.asyncio import create_async_engine

from gw_contracts.content_archive import ContentKeyStore, KeyRing, ObjectStore
from portal_worker.clickhouse import ClickHouse
from portal_worker.content_sink import ContentSink
from portal_worker.migrate import migrate
from portal_worker.settings import WorkerSettings
from portal_worker.usage_sink import UsageSink

logger = logging.getLogger("portal_worker")


def _clickhouse(settings: WorkerSettings) -> ClickHouse:
    return ClickHouse.create(
        settings.clickhouse_url,
        settings.clickhouse_database,
        settings.clickhouse_user,
        settings.clickhouse_password.get_secret_value(),
    )


async def run(settings: WorkerSettings, stop: asyncio.Event | None = None) -> None:
    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    common: dict[str, Any] = {
        "group": settings.consumer_group,
        "consumer": settings.consumer_name,
        "block_ms": settings.block_ms,
        "claim_idle_ms": settings.claim_idle_ms,
    }
    valkey = redis.from_url(settings.valkey_url)
    ch = _clickhouse(settings)
    engine = create_async_engine(settings.database_url, pool_size=5)
    try:
        sinks: list[UsageSink | ContentSink] = [
            UsageSink(valkey, ch, batch_size=settings.batch_size, **common)
        ]
        if settings.content_archive:
            # 主密钥缺失时启动即失败，不能静默地不留存
            keyring = KeyRing.parse(settings.content_kek.get_secret_value())
            objects = ObjectStore.create(
                settings.s3_endpoint,
                settings.s3_bucket,
                settings.s3_access_key,
                settings.s3_secret_key.get_secret_value(),
                settings.s3_region,
            )
            await objects.ensure_bucket()
            sinks.append(
                ContentSink(
                    valkey,
                    ContentKeyStore(engine, keyring),
                    objects,
                    batch_size=settings.content_batch_size,
                    **common,
                )
            )
        else:
            logger.warning("content archive is DISABLED (WORKER_CONTENT_ARCHIVE=false)")
        logger.info(
            "portal_worker consuming %s as %s",
            ", ".join(sink.stream for sink in sinks),
            settings.consumer_name,
        )
        async with asyncio.TaskGroup() as group:
            for sink in sinks:
                group.create_task(sink.run(stop))
    finally:
        await engine.dispose()
        await ch.aclose()
        await valkey.aclose()


async def migrate_clickhouse(settings: WorkerSettings) -> list[str]:
    ch = _clickhouse(settings)
    try:
        applied = await migrate(ch)
    finally:
        await ch.aclose()
    logger.info("clickhouse migrations applied: %s", applied or "none")
    return applied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portal_worker")
    parser.add_argument("command", choices=["run", "migrate-clickhouse"])
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 每次写入一行请求日志太吵
    settings = WorkerSettings()
    if args.command == "run":
        asyncio.run(run(settings))
    else:
        asyncio.run(migrate_clickhouse(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
