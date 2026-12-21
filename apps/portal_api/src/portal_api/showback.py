"""按相同部门的完整自然周、月对比用量。试算仅用于筛选候选项。"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.cost_report import CostReport, CostRow, yuan
from portal_api.models import ApiToken, TokenStatus


def periods(anchor: date, cadence: Literal["week", "month"]) -> tuple[date, date, date]:
    if cadence == "week":
        start = anchor - timedelta(days=anchor.weekday())
        return start - timedelta(days=7), start, start + timedelta(days=7)
    start = anchor.replace(day=1)
    return (
        (start - timedelta(days=1)).replace(day=1),
        start,
        (start + timedelta(days=31)).replace(day=1),
    )


class Driver(BaseModel):
    key: str | None = None
    name: str
    calls: int
    amount: str
    failed: int
    missing: int
    candidate: str | None = None


class Showback(BaseModel):
    previous: date
    start: date
    until: date
    total: str
    prior: str
    change: str | None
    projects: list[Driver]
    models: list[Driver]
    idle: list[str]
    anomalies: list[str]
    actions: list[str]
    cache_read: int
    cache_share: str | None
    attribution: str | None
    unassigned: int
    incomplete: bool


def metrics(row: CostRow, discount: int = 0) -> Driver:
    missing = row.cost_unknown_calls + row.cost_missing_calls
    return Driver(
        key=row.key,
        name=row.label or "未分配",
        calls=row.calls,
        amount=yuan(row.cost_micros),
        failed=row.failed_calls,
        missing=missing,
        candidate=yuan(row.cost_micros * discount // 100) if discount and not missing else None,
    )


def ratio(part: int, total: int) -> str | None:
    return f"{Decimal(part) * 100 / total:.2f}%" if total else None


async def analyze(
    session: AsyncSession,
    prior: CostReport,
    projects: CostReport,
    models: CostReport,
    tokens: CostReport,
    *,
    discount: int,
    timezone: str,
    today: date,
) -> Showback:
    total = projects.total
    previous = prior.total
    anomalies = []
    actions = []
    missing = total.cost_unknown_calls + total.cost_missing_calls
    unassigned = sum(r.calls for r in projects.rows if not r.key)
    estimates_ready = not (missing or previous.cost_unknown_calls or previous.cost_missing_calls)
    incomplete = not estimates_ready or projects.end > today
    if any(
        r.total.calls != total.calls or r.total.cost_micros != total.cost_micros
        for r in (models, tokens)
    ):
        incomplete = True
        estimates_ready = False
        anomalies.append("汇总正在更新，维度合计不一致。请稍后重新读取。")
    if missing:
        anomalies.append(f"本期 {missing} 次调用成本缺失或状态未知")
        actions.append("补齐价格并重算日汇总，再做正式分摊。")
    if previous.cost_unknown_calls + previous.cost_missing_calls:
        anomalies.append("上期含成本不明的调用")
    if projects.end > today:
        anomalies.append("本期尚未结束，暂不计算整期环比")
    if unassigned:
        anomalies.append(f"{unassigned} 次调用缺少项目归属")
        actions.append("检查应用所属项目，在路由页核对强制归属规则。")
    if total.failed_calls:
        anomalies.append(
            f"失败 {total.failed_calls} 次，失败率 {ratio(total.failed_calls, total.calls)}"
        )
        actions.append("对照调用明细的失败原因，优先排查重试和限流。")
    change = (
        None
        if incomplete
        else ratio(total.cost_micros - previous.cost_micros, previous.cost_micros)
    )
    if change and total.cost_micros * 10 > previous.cost_micros * 13:
        anomalies.append(f"较上期增长 {change}，超过 30% 提醒线")
    active = select(ApiToken).where(
        ApiToken.department_id.is_not(None), ApiToken.status == TokenStatus.ACTIVE
    )
    if projects.department_id:
        active = active.where(ApiToken.department_id == projects.department_id)
    seen = {r.key for r in tokens.rows if r.calls}
    idle = []
    if projects.end <= today and total.calls:
        for t in await session.scalars(active.order_by(ApiToken.alias)):
            if (
                t.created_at.astimezone(ZoneInfo(timezone)).date() < projects.start
                and str(t.id) not in seen
            ):
                idle.append(t.alias + " · " + str(t.id)[-6:])
                if len(idle) == 20:
                    break
    if idle:
        actions.append("核实未见调用的令牌是否仍在使用，确认汇总覆盖后再轮换或停用。")
    if models.rows:
        actions.append("按模型成本排序做降档试验。用同一批试题比较质量及延迟，再调整路由。")
    if total.input_tokens and not total.cache_read_tokens:
        actions.append("未观察到缓存读取。核对供应商支持范围和重复前缀，避免跨租户复用。")
    return Showback(
        previous=prior.start,
        start=projects.start,
        until=projects.end,
        total=yuan(total.cost_micros),
        prior=yuan(previous.cost_micros),
        change=change,
        projects=[metrics(r) for r in projects.rows[:10]],
        models=[metrics(r, discount if estimates_ready else 0) for r in models.rows[:10]],
        idle=idle,
        anomalies=anomalies,
        actions=actions,
        cache_read=total.cache_read_tokens,
        cache_share=ratio(total.cache_read_tokens, total.input_tokens + total.cache_read_tokens),
        attribution=ratio(total.calls - unassigned, total.calls),
        unassigned=unassigned,
        incomplete=incomplete,
    )
