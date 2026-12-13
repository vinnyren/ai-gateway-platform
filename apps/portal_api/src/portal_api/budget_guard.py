"""部门配额第二层：门户对账发现超额即停用并告警（方案 5.4、选型方案「部门配额超额停用」）。

第一层是 LiteLLM team 原生预算（超限 429），按 LiteLLM 自己记录的 spend 与滚动窗口计算。
这里是门户侧的独立核对：用 portal_worker 写入 ClickHouse 的用量日汇总（usage_daily），
按报表时区的自然周期（日 / ISO 周 / 自然月）汇总部门花费，超过预算即封禁 team
（`/team/block`，该部门所有令牌立即被拒），写审计并以非零退出让 CronJob 告警。
进入新周期或预算经审批调高后，下一次运行自动解封。

只解封由本任务停用的 team（department.budget_suspended），不会动人工封禁。
用量汇总有分钟级延迟（worker 每 10 分钟重算），这一层兜的是 LiteLLM 计数漂移、
窗口口径差异和事件丢失，不替代第一层的实时拦截。
"""

import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from portal_api import audit
from portal_api.models import BudgetPeriod, Department
from portal_api.projection import team_id_for

logger = logging.getLogger("portal_api.budget_guard")

SYSTEM_ACTOR = audit.Actor(subject="system:budget-guard", realm="system")

_SPEND_SQL = """
SELECT principal_id, toInt64(sum(cost_micros)) AS cost_micros
FROM usage_daily FINAL
WHERE principal_kind = 'department'
  AND day >= {start:Date} AND day <= {today:Date}
  AND principal_id IN {ids:Array(String)}
GROUP BY principal_id
"""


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


async def period_spend(
    ch: ClickHouse, departments: Iterable[tuple[uuid.UUID, date]], today: date
) -> dict[uuid.UUID, int]:
    """各部门自 start 起到 today（含）的花费（微元）。同一起始日的部门合并成一次查询。"""
    by_start: dict[date, list[str]] = defaultdict(list)
    for department_id, start in departments:
        by_start[start].append(str(department_id))
    spend: dict[uuid.UUID, int] = {}
    for start, ids in by_start.items():
        rows = await ch.query(
            _SPEND_SQL, {"start": start.isoformat(), "today": today.isoformat(), "ids": ids}
        )
        for row in rows:
            spend[uuid.UUID(row["principal_id"])] = int(row["cost_micros"])
    return spend


@dataclass
class GuardReport:
    checked: int = 0
    suspended: list[uuid.UUID] = field(default_factory=list)  # 本次新停用
    resumed: list[uuid.UUID] = field(default_factory=list)  # 本次恢复
    still_suspended: list[uuid.UUID] = field(default_factory=list)
    # 超额但 team 已被人工封禁：不接管这次封禁，免得日后自动解封把人工封禁一并解掉
    manually_blocked: list[uuid.UUID] = field(default_factory=list)
    failed: list[uuid.UUID] = field(default_factory=list)  # 网关调用失败，下次重试

    @property
    def alert(self) -> bool:
        return bool(self.suspended or self.failed)


def _state(department: Department, spend: int, start: date | None) -> dict[str, object]:
    return {
        "budget_micros": department.budget_micros,
        "period": department.budget_period.value if department.budget_period else None,
        "period_start": start.isoformat() if start else None,
        "spend_micros": spend,
        "budget_suspended": department.budget_suspended,
    }


async def enforce(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: LiteLLMAdmin,
    ch: ClickHouse,
    today: date,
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
        ch, ((i, start) for i, start in plan.items() if start is not None), today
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
            used = spend.get(department_id, 0)
            over = department.budget_micros is not None and used > department.budget_micros
            if over == department.budget_suspended:
                if over:
                    report.still_suspended.append(department_id)
                continue
            before = _state(department, used, start)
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
                    continue
                # 先改网关再提交：网关成功而提交失败时，解封会在下次运行时重复同一个幂等调用
                await litellm.set_team_blocked(team_id, over)
            except LiteLLMAdminError as exc:
                logger.error(
                    "budget guard: department %s gateway call failed: %s", department_id, exc
                )
                report.failed.append(department_id)
                continue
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
                    used,
                    department.budget_micros,
                )
                report.suspended.append(department_id)
            else:
                logger.info("budget guard: department %s resumed", department_id)
                report.resumed.append(department_id)
    return report
