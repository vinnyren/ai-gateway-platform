"""Keep the persistent local demo functional without fixture scripts or a cron job."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts import job_runs
from portal_api import maintenance
from portal_api.api.key_policy_routes import reconcile_grants
from portal_api.db import make_engine
from portal_api.lens_worker import tick
from portal_api.settings import Settings

LOG = logging.getLogger("demo.tasks")


async def due(engine: AsyncEngine, settings: Settings, task: str, interval: timedelta) -> None:
    now = datetime.now(UTC)
    async with engine.connect() as conn:
        previous = (
            await conn.execute(
                text("SELECT finished_at, exit_code FROM maintenance_run WHERE task=:task"),
                {"task": task},
            )
        ).one_or_none()
    if previous:
        if task == "issue-statements" and previous.exit_code:
            interval = timedelta(minutes=5)
        if now - previous.finished_at < interval:
            return
    code = 1
    # Only local readback and balance checks. Deliberately exclude external dispatch,
    # infrastructure changes and destructive maintenance.
    maintenance.FINDINGS.differences = maintenance.FINDINGS.difference_micros = None
    try:
        if task == "retry-checks":
            code = await maintenance.retry_checks(settings)
        elif task == "reconcile-ledger":
            code = await maintenance.reconcile_ledger(settings)
        elif task == "issue-statements":
            code = await maintenance.issue_statements_task(settings, None)
        elif task == "reconcile-payments":
            code = await maintenance.reconcile_payments(settings, None)
        else:
            raise ValueError("unsupported local task")
    finally:
        await job_runs.record(
            engine,
            task,
            started_at=now,
            finished_at=datetime.now(UTC),
            exit_code=code,
            findings=maintenance.FINDINGS,
        )


async def work(app: FastAPI, engine: AsyncEngine, stop: asyncio.Event) -> None:
    settings = app.state.settings
    while not stop.is_set():
        for task, interval in (
            ("retry-checks", timedelta(seconds=8)),
            ("reconcile-ledger", timedelta(minutes=15)),
            ("reconcile-payments", timedelta(hours=24)),
            ("issue-statements", timedelta(hours=6)),
        ):
            try:
                await due(engine, settings, task, interval)
            except Exception as exc:
                LOG.warning("local %s failed (%s)", task, type(exc).__name__)
        try:
            async with app.state.sessionmaker() as session:
                await tick(session, app.state.clickhouse)
            await reconcile_grants(app.state.sessionmaker, app.state.litellm)
        except Exception as exc:
            LOG.warning("local review failed (%s)", type(exc).__name__)
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), 8)


@asynccontextmanager
async def background(app: FastAPI) -> AsyncIterator[None]:
    settings = app.state.settings
    if settings.env != "e2e" or settings.alipay_app_id or settings.wechat_mchid:
        raise RuntimeError("only available for sandbox payments in the local demo")
    engine = make_engine(settings.database_url)
    stop = asyncio.Event()
    runner = asyncio.create_task(work(app, engine, stop))
    try:
        yield
    finally:
        stop.set()
        await runner
        await engine.dispose()
