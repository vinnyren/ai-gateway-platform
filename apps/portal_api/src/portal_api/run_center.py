"""运行中心。任务记录来自定时任务上报，只有两个只读对账检查可以人工重试。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import audit

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Task:
    label: str
    group: str
    minutes: int
    retry: bool = False
    internal: bool = False


TASKS = {
    "reconcile-payments-manual": Task("指定账日对账", "资金与结算", 0),
    "reconcile": Task("审批投影同步", "网关与渠道", 30),
    "probe-schedule": Task("每日验真抽检", "网关与渠道", 1500),
    "hosted-health": Task("自托管节点巡检", "网关与渠道", 10, retry=True),
    "project-channels": Task("渠道与成本同步", "网关与渠道", 30),
    "experiment-guard": Task("内部实验隔离巡检", "网关与渠道", 30),
    "reconcile-ledger": Task("账本对账", "资金与结算", 180, retry=True),
    "reconcile-payments": Task("渠道三方对账", "资金与结算", 1800, retry=True),
    "poll-payments": Task("查单与退款执行", "资金与结算", 30),
    "issue-statements": Task("月结出账", "资金与结算", 46080),
    "overdue-guard": Task("逾期停用与恢复", "资金与结算", 180),
    "shred-content": Task("到期内容销毁", "审计与留存", 1800),
    "anchor-audit": Task("审计链锚定", "审计与留存", 1800),
    "moderation-guard": Task("内容违规处置", "审计与留存", 15),
    "prune-usage-records": Task("结算明细清理", "审计与留存", 1800),
    "prune-moderation-events": Task("违规记录清理", "审计与留存", 1800),
    "archive-usage": Task("用量归档", "审计与留存", 46080),
    "budget-guard": Task("部门配额核对", "内控", 180, internal=True),
    "sync-staff": Task("员工账号同步", "内控", 180, internal=True),
    "send-sms": Task("短信投递", "消息通知", 15),
    "send-email": Task("邮件投递", "消息通知", 15),
    "notify-alerts": Task("用量与额度提醒", "消息通知", 60),
    "retry-checks": Task("对账重试处理", "资金与结算", 15),
}


class Run(BaseModel):
    id: int
    task: str
    started_at: datetime
    finished_at: datetime
    exit_code: int
    last_success_at: datetime | None
    differences: int | None
    difference_micros: int | None


class Retry(BaseModel):
    id: int
    task: str
    run_id: int
    requested_at: datetime
    requested_by: str
    started_at: datetime | None
    finished_at: datetime | None
    exit_code: int | None


class TaskStatus(BaseModel):
    task: str
    label: str
    group: str
    minutes: int
    state: str
    latest: Run | None
    retry: Retry | None
    retryable: bool
    local_schedule: str | None = None


def visible(task: str, internal: bool) -> bool:
    return task in TASKS and (internal or not TASKS[task].internal)


async def overview(session: AsyncSession, internal: bool) -> list[TaskStatus]:
    last = {
        row.task: Run.model_validate(row)
        for row in (
            await session.execute(
                text("SELECT DISTINCT ON (task) * FROM maintenance_history ORDER BY task,id DESC")
            )
        ).mappings()
    }
    retries = {
        row.task: Retry.model_validate(row)
        for row in (
            await session.execute(
                text("SELECT DISTINCT ON (task) * FROM maintenance_retry ORDER BY task,id DESC")
            )
        ).mappings()
    }
    now = datetime.now(UTC)
    items = []
    for key, config in TASKS.items():
        if not visible(key, internal):
            continue
        latest, retry = last.get(key), retries.get(key)
        state = "unknown"
        if latest:
            if latest.exit_code != 0 or latest.differences:
                state = "failed"
            elif config.minutes and now - latest.finished_at > timedelta(minutes=config.minutes):
                state = "stale"
            else:
                state = "ok"
        if retry and not retry.finished_at:
            state = "stale" if now - retry.requested_at > timedelta(minutes=15) else "queued"
        items.append(
            TaskStatus(
                task=key,
                label=config.label,
                group=config.group,
                minutes=config.minutes,
                state=state,
                latest=latest,
                retry=retry,
                retryable=bool(
                    config.retry
                    and latest
                    and state in ("failed", "stale")
                    and (not retry or (retry.finished_at and retry.run_id != latest.id))
                ),
            )
        )
    return items


async def request_retry(
    session: AsyncSession, actor: audit.Actor, task: str, run_id: int, note: str
) -> Retry:
    if task not in TASKS or not TASKS[task].retry:
        raise HTTPException(403, "此任务只支持查看")
    status = next(s for s in await overview(session, True) if s.task == task)
    if not status.retryable or not status.latest or status.latest.id != run_id:
        raise HTTPException(409, "运行状态已变化或已有重试，请刷新后查看")
    row = (
        (
            await session.execute(
                text("""
        INSERT INTO maintenance_retry(task,run_id,requested_by)
        SELECT :task,:run_id,:actor
        WHERE :run_id = (SELECT max(id) FROM maintenance_history WHERE task=:task)
        ON CONFLICT DO NOTHING RETURNING *
    """),
                {"task": task, "run_id": run_id, "actor": actor.subject},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise HTTPException(409, "已提交或运行记录已变化")
    await audit.append(
        session,
        actor,
        "maintenance.retry",
        "maintenance_run",
        task,
        after={"retry_id": row.id, "run_id": run_id},
        note=note,
    )
    return Retry.model_validate(row)


Check = Callable[[str, datetime], Awaitable[int]]


async def process_one(sessions: async_sessionmaker[AsyncSession], check: Check) -> int:
    """只执行只读检查。持行锁认领一条，进程意外退出后由下轮接手。"""
    async with sessions() as session, session.begin():
        row = (
            await session.execute(
                text("""
            SELECT r.id,r.task,r.run_id,h.started_at,
               (SELECT max(id) FROM maintenance_history WHERE task=r.task) AS newest
            FROM maintenance_retry r LEFT JOIN maintenance_history h ON h.id=r.run_id
            WHERE r.finished_at IS NULL ORDER BY r.id LIMIT 1 FOR UPDATE OF r SKIP LOCKED
        """)
            )
        ).one_or_none()
        if row is None:
            return 0
        start = datetime.now(UTC)
        code = 2  # 计划任务已覆盖该次请求，不重复核对
        if row.run_id == row.newest and row.task in TASKS and TASKS[row.task].retry:
            try:
                async with asyncio.timeout(300):
                    code = await check(row.task, row.started_at)
            except Exception:
                logger.exception("retry failed for %s", row.task)
                code = 1
        await session.execute(
            text("""
            UPDATE maintenance_retry SET started_at=:start,
                finished_at=clock_timestamp(),exit_code=:code
            WHERE id=:id
        """),
            {"id": row.id, "start": start, "code": code},
        )
        await audit.append(
            session,
            audit.Actor("system:retry-checks", "system"),
            "maintenance.retry_result",
            "maintenance_run",
            row.task,
            after={"retry_id": row.id, "exit_code": code},
        )
        return int(code == 1)
