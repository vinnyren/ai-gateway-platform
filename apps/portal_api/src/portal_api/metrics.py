"""portal_api 指标（方案 11.1）：接口请求量与时延、定时任务运行结果（含对账差额）。

定时任务的结果由任务自己写进 maintenance_run（gw_contracts.job_runs），这里周期性读出：
- gw_job_last_success_timestamp_seconds：最近一次成功结束时间，判断任务是否停摆
- gw_job_last_exit_code：最近一次退出码，非零即失败
- gw_reconcile_differences / gw_reconcile_difference_micros：对账类任务最近一次的差异条数与差额

多副本各自导出同样的值，告警规则按 max by (task) 聚合。
"""

import asyncio
import contextlib
import logging
import time

from fastapi import FastAPI
from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gw_contracts import job_runs

logger = logging.getLogger("portal_api.metrics")

HTTP_REQUESTS = Counter("gw_http_requests_total", "门户接口请求数", ["method", "route", "status"])
HTTP_SECONDS = Histogram(
    "gw_http_request_seconds",
    "门户接口耗时",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
JOB_LAST_SUCCESS = Gauge(
    "gw_job_last_success_timestamp_seconds", "定时任务最近一次成功结束的时间", ["task"]
)
JOB_LAST_FINISHED = Gauge(
    "gw_job_last_finished_timestamp_seconds", "定时任务最近一次结束的时间", ["task"]
)
JOB_LAST_EXIT_CODE = Gauge("gw_job_last_exit_code", "定时任务最近一次的退出码", ["task"])
RECONCILE_DIFFERENCES = Gauge(
    "gw_reconcile_differences", "对账任务最近一次发现的差异条数", ["task"]
)
RECONCILE_DIFFERENCE_MICROS = Gauge(
    "gw_reconcile_difference_micros", "对账任务最近一次发现的差额（微元，绝对值之和）", ["task"]
)


def instrument(app: FastAPI) -> None:
    """按路由模板计数（不用原始路径，避免 id 进标签导致基数爆炸）；未匹配路由记为 unmatched。

    用纯 ASGI 中间件而不是 BaseHTTPMiddleware：后者会缓冲、改写流式响应（CSV 导出、下载）。
    """
    app.add_middleware(_Observe)


class _Observe:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            method = str(scope.get("method", ""))
            HTTP_REQUESTS.labels(method, route, str(status)).inc()
            HTTP_SECONDS.labels(method, route).observe(time.perf_counter() - started)


async def refresh_jobs(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with sessionmaker() as session:
        runs = await job_runs.load_all(session)
    for run in runs:
        JOB_LAST_FINISHED.labels(run.task).set(run.finished_at.timestamp())
        JOB_LAST_EXIT_CODE.labels(run.task).set(run.exit_code)
        if run.last_success_at is not None:
            JOB_LAST_SUCCESS.labels(run.task).set(run.last_success_at.timestamp())
        if run.differences is not None:
            RECONCILE_DIFFERENCES.labels(run.task).set(run.differences)
        if run.difference_micros is not None:
            RECONCILE_DIFFERENCE_MICROS.labels(run.task).set(run.difference_micros)


async def run_periodic(
    sessionmaker: async_sessionmaker[AsyncSession], stop: asyncio.Event, interval: float
) -> None:
    while not stop.is_set():
        try:
            await refresh_jobs(sessionmaker)
        except Exception:
            logger.exception("refreshing job metrics failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), interval)
