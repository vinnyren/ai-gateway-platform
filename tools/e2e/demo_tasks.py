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
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.plans import BILLING_TZ
from portal_api import billing_clock, channels, maintenance, probe_schedule, supply_guard
from portal_api.api.key_policy_routes import reconcile_grants
from portal_api.db import make_engine, make_sessionmaker
from portal_api.lens_worker import tick
from portal_api.settings import Settings

LOG = logging.getLogger("demo.tasks")


# Installation scope only. Intervals and the descriptions shown to staff share one source.
SCHEDULE = {
    "retry-checks": (8, "处理已批准的只读复核"),
    "reconcile-ledger": (900, "核对账本和补点策略"),
    "reconcile-payments": (86400, "独立测试账对账"),
    "overdue-guard": (3600, "按账单到期日、宽限和豁免期限检查停用与恢复"),
    "issue-statements": (21600, "上一自然月，失败后 5 分钟重试"),
    "poll-payments": (120, "仅沙箱查单及执行已批准的沙箱退款"),
    "notify-alerts": (300, "站内提醒与已订阅报表，不外发"),
    "reconcile": (300, "同步批准项、轮换到期及权限复核"),
    "budget-guard": (900, "核对部门额度及暂停状态"),
    "experiment-guard": (600, "核对实验渠道和部门使用范围"),
    "hosted-health": (120, "仅巡检已核验且开启预案的本机节点，不调用个人套餐"),
    "probe-schedule": (900, "按日建单，正式档案等待授权采集"),
}


def describe(seconds: int, note: str) -> str:
    interval = f"{seconds} 秒" if seconds < 60 else f"{seconds // 60} 分钟"
    if seconds >= 3600 and seconds % 3600 == 0:
        interval = f"{seconds // 3600} 小时"
    return f"本机每 {interval} · {note}"


async def hosted_health(engine: AsyncEngine, settings: Settings) -> int:
    if settings.env != "e2e" or not settings.hosted() or settings.simulated_gateway:
        raise RuntimeError("缺少已核验的本机服务")
    sessions = make_sessionmaker(engine)
    box = channels.SecretBox.from_settings(settings)
    watched = await supply_guard.scheduled(
        sessions,
        box,
        False,
        settings.gateway_valkey_url or settings.valkey_url,
        settings.hosted(),
        local_only=True,
    )
    admin = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    try:
        failures = 0
        for uid in watched:
            async with sessions() as session:
                status = await supply_guard.current(session, uid)
            if status.automatic and status.state in ("held", "open"):
                failures += 1
            if await channels.project(sessions, admin, box, uid):
                failures += 1
        return int(bool(failures))
    finally:
        await admin.aclose()


async def due(engine: AsyncEngine, settings: Settings, task: str, interval: timedelta) -> None:
    financial = task in {"issue-statements", "overdue-guard"}
    now = billing_clock.now() if financial else datetime.now(UTC)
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
    # Only local business tasks. Deliberately exclude external dispatch,
    # infrastructure changes and destructive maintenance.
    maintenance.FINDINGS.differences = maintenance.FINDINGS.difference_micros = None
    try:
        if task == "retry-checks":
            code = await maintenance.retry_checks(settings)
        elif task == "reconcile-ledger":
            code = await maintenance.reconcile_ledger(settings)
        elif task == "overdue-guard":
            code = await maintenance.overdue_guard_task(settings)
        elif task == "issue-statements":
            code = await maintenance.issue_statements_task(settings, None)
        elif task == "reconcile-payments":
            code = await maintenance.reconcile_payments(settings, None)
        elif task == "poll-payments":
            if (
                settings.env != "e2e"
                or not settings.local_clearing_socket
                or settings.alipay_app_id
                or settings.wechat_mchid
            ):
                raise RuntimeError("仅允许独立沙箱收付")
            code = await maintenance.poll_payments(settings)
        elif task == "notify-alerts":
            code = await maintenance.notify_alerts_task(settings, queue_external=False)
        elif task == "reconcile":
            code = await maintenance.reconcile(settings)
        elif task == "budget-guard":
            code = await maintenance.budget_guard(settings)
        elif task == "experiment-guard":
            code = await maintenance.experiment_guard_task(settings)
        elif task == "hosted-health":
            code = await hosted_health(engine, settings)
        elif task == "probe-schedule":
            # Passing no supplier settings queues real profiles without external collection.
            code = int(
                bool(
                    await probe_schedule.schedule(
                        make_sessionmaker(engine), now.astimezone(BILLING_TZ)
                    )
                )
            )
        else:
            raise ValueError("unsupported local task")
    finally:
        await job_runs.record(
            engine,
            task,
            started_at=now,
            finished_at=billing_clock.now() if financial else datetime.now(UTC),
            exit_code=code,
            findings=maintenance.FINDINGS,
        )


async def work(app: FastAPI, engine: AsyncEngine, stop: asyncio.Event) -> None:
    settings = app.state.settings
    while not stop.is_set():
        for task, (seconds, _) in SCHEDULE.items():
            if task not in app.state.local_schedule:
                continue
            interval = timedelta(seconds=seconds)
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
    app.state.local_schedule = {
        task: describe(seconds, note)
        for task, (seconds, note) in SCHEDULE.items()
        if (settings.internal_control_enabled or task not in {"budget-guard", "experiment-guard"})
        and (task != "hosted-health" or (settings.hosted() and not settings.simulated_gateway))
    }
    engine = make_engine(settings.database_url)
    stop = asyncio.Event()
    runner = asyncio.create_task(work(app, engine, stop))
    try:
        yield
    finally:
        stop.set()
        await runner
        await engine.dispose()
