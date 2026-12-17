"""定时任务（CronJob）的最近一次运行结果，门户与 portal_worker 共用（方案 11.1 可观测）。

批处理任务跑完就退出，Prometheus 抓不到它们自己的指标。所以每个任务结束时把结果写进
门户库的 maintenance_run 表（迁移 0020），portal_api 周期性读出来作为指标：
最近一次成功时间（判断任务是否停摆）、最近一次退出码、对账类任务的差异条数与差额。

记录失败只记日志，不改变任务本身的退出码：监控记录不能反过来让业务任务失败。
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

logger = logging.getLogger("gw_contracts.job_runs")


@dataclass(frozen=True, slots=True)
class JobRun:
    task: str
    started_at: datetime
    finished_at: datetime
    exit_code: int
    last_success_at: datetime | None
    differences: int | None
    difference_micros: int | None


@dataclass(slots=True)
class Findings:
    """对账类任务在运行中填写；其他任务保持为 None。"""

    differences: int | None = None
    difference_micros: int | None = None


async def record(
    engine: AsyncEngine,
    task: str,
    *,
    started_at: datetime,
    finished_at: datetime,
    exit_code: int,
    findings: Findings | None = None,
) -> None:
    findings = findings or Findings()
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO maintenance_run (task, started_at, finished_at, exit_code,"
                    " last_success_at, differences, difference_micros)"
                    " VALUES (:task, :started, :finished, :code,"
                    "  CASE WHEN :code = 0 THEN CAST(:finished AS timestamptz) END,"
                    "  :differences, :micros)"
                    " ON CONFLICT (task) DO UPDATE SET"
                    "  started_at = EXCLUDED.started_at,"
                    "  finished_at = EXCLUDED.finished_at,"
                    "  exit_code = EXCLUDED.exit_code,"
                    "  last_success_at = COALESCE(EXCLUDED.last_success_at,"
                    "   maintenance_run.last_success_at),"
                    "  differences = EXCLUDED.differences,"
                    "  difference_micros = EXCLUDED.difference_micros"
                ),
                {
                    "task": task,
                    "started": started_at,
                    "finished": finished_at,
                    "code": exit_code,
                    "differences": findings.differences,
                    "micros": findings.difference_micros,
                },
            )
    except Exception:
        logger.exception("cannot record run of %s", task)


async def load_all(db: AsyncSession | AsyncConnection) -> list[JobRun]:
    rows = await db.execute(
        text(
            "SELECT task, started_at, finished_at, exit_code, last_success_at,"
            " differences, difference_micros FROM maintenance_run ORDER BY task"
        )
    )
    return [JobRun(*row) for row in rows]
