"""portal_worker 入口。

python -m portal_worker run                 # 消费结算事件，写 ClickHouse
python -m portal_worker migrate-clickhouse  # 执行 ClickHouse schema 迁移
"""

import argparse
import asyncio
import contextlib
import logging
import signal
import sys

import redis.asyncio as redis

from portal_worker.clickhouse import ClickHouse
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
    valkey = redis.from_url(settings.valkey_url)
    ch = _clickhouse(settings)
    sink = UsageSink(
        valkey,
        ch,
        group=settings.consumer_group,
        consumer=settings.consumer_name,
        batch_size=settings.batch_size,
        block_ms=settings.block_ms,
        claim_idle_ms=settings.claim_idle_ms,
    )
    logger.info("portal_worker consuming usage events as %s", settings.consumer_name)
    try:
        await sink.run(stop)
    finally:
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
