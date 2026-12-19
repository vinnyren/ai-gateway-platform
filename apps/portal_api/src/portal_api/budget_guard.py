"""部门配额第二层：门户对账发现超额即停用并告警（方案 5.4、选型方案「部门配额超额停用」）。

第一层是 LiteLLM team 原生预算（超限 429），按 LiteLLM 自己记录的 spend 与滚动窗口计算。
这里是门户侧的独立核对：用 portal_worker 写入 ClickHouse 的用量日汇总（usage_daily），
按报表时区的自然周期（日 / ISO 周 / 自然月）汇总部门花费，超过预算即封禁 team
（`/team/block`，该部门所有令牌立即被拒），写审计并以非零退出让 CronJob 告警。
同账期数据有缺口时保留预算停用。新周期和已审批的调额独立判断。

只解封由本任务停用的 team（department.budget_suspended），不会动人工封禁。
用量汇总有分钟级延迟（worker 每 10 分钟重算），这一层兜的是 LiteLLM 计数漂移、
窗口口径差异和事件丢失，不替代第一层的实时拦截。
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from portal_api import audit
from portal_api.budget_spend import PeriodSpend, period_spend
from portal_api.models import AuditLog, BudgetPeriod, Department
from portal_api.projection import team_id_for

logger = logging.getLogger("portal_api.budget_guard")

SYSTEM_ACTOR = audit.Actor(subject="system:budget-guard", realm="system")


def period_start(period: BudgetPeriod, today: date) -> date:
    """today 所在自然周期的第一天：日、ISO 周（周一起）、自然月。"""
    match period:
        case BudgetPeriod.DAILY:
            return today
        case BudgetPeriod.WEEKLY:
            return today - timedelta(days=today.weekday())
        case BudgetPeriod.MONTHLY:
            return today.replace(day=1)


def local_today(timezone: str, now: datetime | None = None) -> date:
    return (now or datetime.now(ZoneInfo(timezone))).astimezone(ZoneInfo(timezone)).date()


@dataclass
class GuardReport:
    checked: int = 0
    verification: list[uuid.UUID] = field(default_factory=list)
    suspended: list[uuid.UUID] = field(default_factory=list)  # 本次新停用
    resumed: list[uuid.UUID] = field(default_factory=list)  # 本次恢复
    still_suspended: list[uuid.UUID] = field(default_factory=list)
    # 超额但 team 已被人工封禁：不接管这次封禁，免得日后自动解封把人工封禁一并解掉
    manually_blocked: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)  # 网关调用失败，下次重试

    @property
    def alert(self) -> bool:
        return bool(self.suspended or self.failed)


def _state(
    department: Department, spend: PeriodSpend | None, start: date | None
) -> dict[str, object]:
    return {
        "budget_micros": department.budget_micros,
        "period": department.budget_period.value if department.budget_period else None,
        "period_start": start.isoformat() if start else None,
        "spend_micros": spend.cost_micros if spend else None,
        "usage": spend.model_dump(mode="json") if spend else None,
        "budget_suspended": department.budget_suspended,
    }


CHECK_TYPE = "budget_check"
CLOSED = "budget_check.resolved"


async def latest_check(session: AsyncSession, key: str) -> AuditLog | None:
    return await session.scalar(
        select(AuditLog)
        .where(AuditLog.resource_type == CHECK_TYPE, AuditLog.resource_id == key)
        .order_by(AuditLog.id.desc())
        .limit(1)
    )


async def track_check(
    session: AsyncSession,
    department: Department,
    used: PeriodSpend,
    start: date,
    today: date,
    *,
    actor: audit.Actor = SYSTEM_ACTOR,
    note: str | None = None,
    period: BudgetPeriod | None = None,
) -> AuditLog | None:
    period = period or department.budget_period
    assert period is not None
    key = f"{department.id}:{period.value}:{start}"
    last = await latest_check(session, key)
    pending = last is not None and last.action != CLOSED
    if used.complete and not pending:
        return None
    state = {
        "department_id": str(department.id),
        "period": period.value,
        "start": start.isoformat(),
        "through": today.isoformat(),
        "usage": used.model_dump(mode="json"),
    }
    if pending and last is not None and last.after:
        last_note = note or last.after.get("last_note")
        if isinstance(last_note, str):
            state["last_note"] = last_note
        if not note and last.after == state:
            return last
    action = (
        CLOSED if used.complete else ("budget_check.review" if pending else "budget_check.open")
    )
    return await audit.append(session, actor, action, CHECK_TYPE, key, after=state, note=note)


class Suspension(BaseModel):
    period: BudgetPeriod
    period_start: date
    budget_micros: int
    spend_micros: int

    def covers(self, period: BudgetPeriod, start: date) -> bool:
        return self.period == period and self.period_start == start


async def _keep_suspended(
    session: AsyncSession,
    department: Department,
    start: date,
    used: PeriodSpend,
    over: bool,
) -> bool:
    """新周期仍超额或已知消费增加时更新停用依据，避免下轮误用旧周期或旧金额。"""
    if not over and used.complete:
        return False
    state = await session.scalar(
        select(AuditLog.after)
        .where(
            AuditLog.resource_id == str(department.id),
            AuditLog.action.in_(["department.budget_suspend", "department.budget_reconfirm"]),
        )
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    previous = Suspension.model_validate(state) if state else None
    period, budget = department.budget_period, department.budget_micros
    assert period is not None and budget is not None
    if over:
        if (
            not previous
            or not previous.covers(period, start)
            or used.cost_micros > previous.spend_micros
        ):
            await audit.append(
                session,
                SYSTEM_ACTOR,
                "department.budget_reconfirm",
                "department",
                str(department.id),
                before=state,
                after=_state(department, used, start),
            )
        return True
    if not previous or previous.period != period:
        return True
    if start > previous.period_start:
        return False
    raised = budget > previous.budget_micros and budget >= previous.spend_micros
    return not (start == previous.period_start and raised)


async def enforce(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: LiteLLMAdmin,
    ch: ClickHouse,
    today: date,
    timezone: str = "Asia/Shanghai",
) -> GuardReport:
    async with sessionmaker() as session:
        candidates = (
            await session.scalars(
                select(Department).where(
                    or_(Department.budget_micros.is_not(None), Department.budget_suspended)
                )
            )
        ).all()
        plan = {
            d.id: period_start(d.budget_period, today) if d.budget_period else None
            for d in candidates
        }
    spend = await period_spend(
        ch, ((i, start) for i, start in plan.items() if start is not None), today, timezone
    )

    report = GuardReport(checked=len(plan))
    for department_id, start in plan.items():
        async with sessionmaker() as session, session.begin():
            # 持行锁复核：与预算审批生效（budget._apply 同一把锁）串行，用最新预算判断
            department = await session.get(
                Department, department_id, with_for_update=True, populate_existing=True
            )
            if department is None:
                continue
            if department.budget_period is not None and (
                start is None or period_start(department.budget_period, today) != start
            ):
                continue  # 读取用量之后预算周期被改，留给下次运行
            used = spend[department_id] if department.budget_period else None
            await _apply(session, litellm, report, department, used, start)
            if used is not None and start is not None:
                if not used.complete:
                    report.verification.append(department_id)
                await track_check(session, department, used, start, today)
    return report


async def _apply(
    session: AsyncSession,
    litellm: LiteLLMAdmin,
    report: GuardReport,
    department: Department,
    used: PeriodSpend | None,
    start: date | None,
) -> None:
    department_id = department.id
    before = _state(department, used, start)
    over = (
        used is not None
        and department.budget_micros is not None
        and used.cost_micros > department.budget_micros
    )
    if (
        department.budget_suspended
        and used is not None
        and start is not None
        and await _keep_suspended(session, department, start, used, over)
    ):
        report.still_suspended.append(department_id)
        return
    if over == department.budget_suspended:
        return
    team_id = team_id_for(department_id)
    try:
        if over and (await litellm.team_info(team_id)).get("blocked"):
            # 已被封禁而不是本任务停用的：留给人工处理。代价是若上次运行网关成功而
            # 提交失败，本次也会当成人工封禁跳过——team 保持封禁，偏安全
            logger.warning(
                "budget guard: department %s over budget but team already blocked "
                "outside the guard; leaving it to manual handling",
                department_id,
            )
            report.manually_blocked.append(department_id)
            return
        # 先改网关再提交：网关成功而提交失败时，解封会在下次运行时重复同一个幂等调用
        await litellm.set_team_blocked(team_id, over)
    except LiteLLMAdminError as exc:
        logger.error("budget guard: department %s gateway call failed: %s", department_id, exc)
        report.failed.append(department_id)
        return
    department.budget_suspended = over
    await audit.append(
        session,
        SYSTEM_ACTOR,
        "department.budget_suspend" if over else "department.budget_resume",
        "department",
        str(department_id),
        before=before,
        after=_state(department, used, start),
    )
    if over:
        logger.warning(
            "budget guard: department %s (%s) suspended, spend %d > budget %d micros",
            department_id,
            department.name,
            before["spend_micros"],
            department.budget_micros,
        )
        report.suspended.append(department_id)
    else:
        logger.info("budget guard: department %s resumed", department_id)
        report.resumed.append(department_id)
