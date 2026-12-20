"""portal_worker 入口。

python -m portal_worker run                 # 消费结算事件：客户组织调用结算入账、写 ClickHouse，
                                            # 定期重算日汇总；
                                            # 消费内容加密写对象存储；复制审计日志到 ClickHouse；
                                            # 把最新价目表同步为 Valkey 售价快照；
                                            # 内容安全命中落库、关键词表同步到 Valkey；
                                            # 重建客户组织余额副本、兜底到期预扣
python -m portal_worker migrate-clickhouse  # 执行 ClickHouse schema 迁移
python -m portal_worker rollup-usage --since 2026-12-01 [--until 2027-01-01]
                                            # 手工回补日汇总（迟到事件、更改报表时区后）
python -m portal_worker archive-usage       # 每月：过了留存期的用量明细归档到对象存储后删除
                                            # （见 usage_archive.py）
"""

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from collections.abc import Coroutine
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import create_async_engine

from gw_contracts import job_runs
from gw_contracts import metrics as metrics_port
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.clickhouse_migrate import migrate
from gw_contracts.content_archive import ContentKeyStore, ObjectStore
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_contracts.valkey import connect
from portal_worker import audit_mirror, billing_sync, metrics, moderation_sink, price_sync
from portal_worker.content_sink import ContentSink
from portal_worker.rollup import UsageStream, rollup, run_periodic
from portal_worker.settings import WorkerSettings
from portal_worker.settlement import Settler
from portal_worker.trace_sink import TraceSink
from portal_worker.usage_archive import archive_usage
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
    # 单实例或 Sentinel 地址均可（gw_contracts.valkey）；XREADGROUP 的阻塞时长须短于读超时
    valkey = connect(settings.valkey_url)
    ch = _clickhouse(settings)
    engine = create_async_engine(settings.database_url, pool_size=5)
    litellm = (
        LiteLLMAdmin.create(
            settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
        )
        if settings.litellm_base_url
        else None
    )
    if litellm is None:
        logger.warning("WORKER_LITELLM_BASE_URL not set: expired holds are released, not recovered")
    try:
        sinks: list[UsageSink | TraceSink | ContentSink | moderation_sink.ModerationSink] = [
            UsageSink(
                valkey,
                ch,
                settler=Settler(engine, valkey),
                batch_size=settings.batch_size,
                **common,
            ),
            TraceSink(valkey, ch, engine=engine, batch_size=settings.batch_size, **common),
            moderation_sink.ModerationSink(valkey, engine, **common),
        ]
        if settings.content_archive:
            # 主密钥缺失时启动即失败，不能静默地不留存
            keys = ContentKeyStore.configured(
                engine,
                settings.content_kek.get_secret_value(),
                settings.content_transit_url,
                settings.content_transit_token_file,
                settings.content_transit_ca,
            )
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
                    keys,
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
        metrics_port.serve()
        async with asyncio.TaskGroup() as group:
            for sink in sinks:
                group.create_task(sink.run(stop))
            group.create_task(
                metrics.run_periodic(
                    valkey,
                    [sink.stream for sink in sinks],
                    settings.consumer_group,
                    stop,
                    interval=settings.metrics_interval_s,
                )
            )
            group.create_task(
                run_periodic(
                    ch,
                    stop,
                    tz=settings.report_timezone,
                    days=settings.rollup_days,
                    interval=settings.rollup_interval_s,
                    stream=UsageStream(valkey, settings.consumer_group),
                )
            )
            group.create_task(
                audit_mirror.run_periodic(
                    engine, ch, stop, interval=settings.audit_mirror_interval_s
                )
            )
            group.create_task(
                price_sync.run_periodic(
                    engine, valkey, stop, interval=settings.price_sync_interval_s
                )
            )
            group.create_task(
                moderation_sink.run_periodic(
                    engine, valkey, stop, interval=settings.price_sync_interval_s
                )
            )
            group.create_task(
                billing_sync.run_periodic(
                    billing_sync.BillingSync(engine, valkey, litellm),
                    stop,
                    resync_interval=settings.balance_sync_interval_s,
                    sweep_interval=settings.hold_sweep_interval_s,
                )
            )
    finally:
        if litellm is not None:
            await litellm.aclose()
        await engine.dispose()
        await ch.aclose()
        await valkey.aclose()


async def migrate_clickhouse(settings: WorkerSettings) -> list[str]:
    ch = _clickhouse(settings)
    try:
        applied = await migrate(ch, settings.clickhouse_cluster, settings.clickhouse_replicas)
    finally:
        await ch.aclose()
    logger.info("clickhouse migrations applied: %s", applied or "none")
    return applied


async def rollup_usage(settings: WorkerSettings, since: date, until: date | None) -> None:
    ch = _clickhouse(settings)
    valkey = connect(settings.valkey_url)
    try:
        end = until or (datetime.now(ZoneInfo(settings.report_timezone)).date() + timedelta(days=1))
        await rollup(
            ch,
            since,
            end,
            settings.report_timezone,
            stream=UsageStream(valkey, settings.consumer_group),
        )
    finally:
        await valkey.aclose()
        await ch.aclose()
    logger.info("usage rollup recomputed %s..%s (%s)", since, end, settings.report_timezone)


async def archive_usage_task(settings: WorkerSettings) -> int:
    ch = _clickhouse(settings)
    objects = ObjectStore.create(
        settings.s3_endpoint,
        settings.usage_archive_bucket,
        settings.s3_access_key,
        settings.s3_secret_key.get_secret_value(),
        settings.s3_region,
    )
    engine = create_async_engine(settings.database_url, pool_size=1)
    try:
        report = await archive_usage(
            ch, objects, db=engine, tz=settings.report_timezone, months=settings.usage_detail_months
        )
    finally:
        await engine.dispose()
        await ch.aclose()
    if report.held:
        logger.warning("archive-usage: retention hold paused archiving at %s", report.held)
    logger.info("archive-usage: months %s, %d rows", report.archived or "none", report.rows)
    if report.late:
        # 已归档月份又出现的迟到明细：已归档，但没有计入日汇总，需人工核对
        logger.error(
            "archive-usage: late rows archived for %s, daily rollup not updated", report.late
        )
        return 1
    return 0


async def _recorded(task: str, settings: WorkerSettings, work: Coroutine[Any, Any, int]) -> int:
    """运行定时任务并把结果记入门户库 maintenance_run（gw_contracts.job_runs）。"""
    started, code = datetime.now(UTC), 1
    try:
        code = await work
        return code
    finally:
        engine = create_async_engine(settings.database_url, pool_size=1)
        try:
            await job_runs.record(
                engine, task, started_at=started, finished_at=datetime.now(UTC), exit_code=code
            )
        finally:
            await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portal_worker")
    parser.add_argument(
        "command", choices=["run", "migrate-clickhouse", "rollup-usage", "archive-usage"]
    )
    parser.add_argument("--since", type=date.fromisoformat, help="rollup-usage：起始日（含）")
    parser.add_argument("--until", type=date.fromisoformat, help="rollup-usage：结束日（不含）")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 每次写入一行请求日志太吵
    settings = WorkerSettings()
    if args.command == "run":
        asyncio.run(run(settings))
    elif args.command == "rollup-usage":
        if args.since is None:
            parser.error("rollup-usage requires --since")
        asyncio.run(rollup_usage(settings, args.since, args.until))
    elif args.command == "archive-usage":
        return asyncio.run(_recorded("archive-usage", settings, archive_usage_task(settings)))
    else:
        asyncio.run(migrate_clickhouse(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
