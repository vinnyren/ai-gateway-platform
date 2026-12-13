"""部门配额第二层：周期花费超出预算 → 停用 team 并告警；新周期或预算调高后恢复。"""

import uuid
from datetime import date
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from portal_api.budget_guard import enforce, period_start
from portal_api.models import AuditLog, BudgetPeriod, Department
from portal_api.projection import team_id_for

ADMIN = "admin-sub"
TODAY = date(2026, 12, 16)  # 周三


def test_period_start() -> None:
    assert period_start(BudgetPeriod.DAILY, TODAY) == TODAY
    assert period_start(BudgetPeriod.WEEKLY, TODAY) == date(2026, 12, 14)
    assert period_start(BudgetPeriod.WEEKLY, date(2026, 12, 14)) == date(2026, 12, 14)
    assert period_start(BudgetPeriod.MONTHLY, TODAY) == date(2026, 12, 1)


async def _department(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    name: str,
    budget: int | None,
    period: BudgetPeriod | None,
) -> uuid.UUID:
    r = await client.post("/api/v1/departments", json={"name": name}, headers=_admin_headers)
    assert r.status_code == 201, r.text
    department_id = uuid.UUID(r.json()["id"])
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(Department)
            .where(Department.id == department_id)
            .values(budget_micros=budget, budget_period=period)
        )
    return department_id


_admin_headers: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _headers(idp: FakeIdP) -> None:
    """建部门要用平台管理员身份；令牌由每个测试自己的 FakeIdP 签发。"""
    _admin_headers.clear()
    _admin_headers.update(idp.headers(ADMIN, ["platform_admin"]))


async def _usage(ch: ClickHouse, department_id: uuid.UUID, day: date, cost: int) -> None:
    row: dict[str, Any] = {
        "principal_kind": "department",
        "principal_id": str(department_id),
        "day": day.isoformat(),
        "project_id": "",
        "token_id": f"tok-{uuid.uuid4().hex[:6]}",
        "employee_id": "",
        "model": "fake-chat",
        "channel_id": "chan-1",
        "calls": 1,
        "failed_calls": 0,
        "input_tokens": 10,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 5,
        "reasoning_tokens": 0,
        "cost_micros": cost,
        "computed_at": "2026-12-16 10:00:00.000",
    }
    await ch.insert("usage_daily", [row])


async def _actions(
    sessionmaker: async_sessionmaker[AsyncSession], resource_id: uuid.UUID
) -> list[str]:
    async with sessionmaker() as session:
        rows = await session.scalars(
            select(AuditLog.action)
            .where(AuditLog.resource_id == str(resource_id), AuditLog.action.like("%budget_%"))
            .order_by(AuditLog.id)
        )
        return list(rows)


async def _suspended(
    sessionmaker: async_sessionmaker[AsyncSession], department_id: uuid.UUID
) -> bool:
    async with sessionmaker() as session:
        department = await session.get(Department, department_id)
        assert department is not None
        return department.budget_suspended


async def test_overrun_suspends_then_new_period_resumes(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    ch: ClickHouse,
) -> None:
    weekly = await _department(client, sessionmaker, "研发部", 1_000_000, BudgetPeriod.WEEKLY)
    monthly = await _department(client, sessionmaker, "市场部", 5_000_000, BudgetPeriod.MONTHLY)
    unbudgeted = await _department(client, sessionmaker, "行政部", None, None)
    # 研发部：上周的花费不计入本周；本周累计 1.2 元 > 1 元
    await _usage(ch, weekly, date(2026, 12, 13), 9_000_000)
    await _usage(ch, weekly, date(2026, 12, 14), 700_000)
    await _usage(ch, weekly, TODAY, 500_000)
    # 市场部：本月 4.9 元，未超；行政部不设预算，花多少都不管
    await _usage(ch, monthly, date(2026, 12, 1), 4_900_000)
    await _usage(ch, unbudgeted, TODAY, 99_000_000)

    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.suspended == [weekly]
    assert report.alert
    assert litellm.teams[team_id_for(weekly)]["blocked"] is True
    assert "blocked" not in litellm.teams[team_id_for(monthly)]
    assert "blocked" not in litellm.teams[team_id_for(unbudgeted)]
    assert await _suspended(sessionmaker, weekly)
    assert await _actions(sessionmaker, weekly) == ["department.budget_suspend"]

    # 重复运行幂等：仍停用，不重复审计，不再告警
    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.suspended == [] and report.still_suspended == [weekly]
    assert not report.alert
    assert await _actions(sessionmaker, weekly) == ["department.budget_suspend"]

    # 下一周：自动恢复
    report = await enforce(sessionmaker, litellm.admin(), ch, date(2026, 12, 21))
    assert report.resumed == [weekly]
    assert litellm.teams[team_id_for(weekly)]["blocked"] is False
    assert not await _suspended(sessionmaker, weekly)
    assert await _actions(sessionmaker, weekly) == [
        "department.budget_suspend",
        "department.budget_resume",
    ]


async def test_budget_raise_or_removal_resumes(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    ch: ClickHouse,
) -> None:
    raised = await _department(client, sessionmaker, "研发部", 1_000_000, BudgetPeriod.DAILY)
    removed = await _department(client, sessionmaker, "市场部", 1_000_000, BudgetPeriod.DAILY)
    for department_id in (raised, removed):
        await _usage(ch, department_id, TODAY, 2_000_000)
    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert sorted(report.suspended) == sorted([raised, removed])

    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(Department).where(Department.id == raised).values(budget_micros=3_000_000)
        )
        await session.execute(
            update(Department)
            .where(Department.id == removed)
            .values(budget_micros=None, budget_period=None)
        )
    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert sorted(report.resumed) == sorted([raised, removed])
    assert litellm.teams[team_id_for(raised)]["blocked"] is False
    assert litellm.teams[team_id_for(removed)]["blocked"] is False


async def test_gateway_failure_is_retried_and_alerts(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    ch: ClickHouse,
) -> None:
    department_id = await _department(client, sessionmaker, "研发部", 1_000_000, BudgetPeriod.DAILY)
    await _usage(ch, department_id, TODAY, 2_000_000)
    litellm.fail_next["/team/block"] = 503
    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.failed == [department_id] and report.alert
    assert not await _suspended(sessionmaker, department_id)
    assert await _actions(sessionmaker, department_id) == []

    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.suspended == [department_id]
    assert litellm.teams[team_id_for(department_id)]["blocked"] is True


async def test_manual_block_is_left_alone(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    ch: ClickHouse,
) -> None:
    """人工封禁的 team（不是本任务停用的）不会被自动解封。"""
    department_id = await _department(client, sessionmaker, "研发部", 1_000_000, BudgetPeriod.DAILY)
    litellm.teams[team_id_for(department_id)]["blocked"] = True
    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.resumed == [] and not report.alert
    assert litellm.teams[team_id_for(department_id)]["blocked"] is True


async def test_over_budget_manual_block_is_not_claimed(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    ch: ClickHouse,
) -> None:
    """超额时 team 已被人工封禁：不记为本任务停用，之后预算调高也不会自动解封。"""
    department_id = await _department(client, sessionmaker, "研发部", 1_000_000, BudgetPeriod.DAILY)
    team = litellm.teams[team_id_for(department_id)]
    team["blocked"] = True
    await _usage(ch, department_id, TODAY, 2_000_000)

    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.manually_blocked == [department_id]
    assert report.suspended == [] and not report.alert
    async with sessionmaker() as session:
        department = await session.get(Department, department_id)
        assert department is not None and department.budget_suspended is False
    assert await _actions(sessionmaker, department_id) == []

    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(Department).where(Department.id == department_id).values(budget_micros=5_000_000)
        )
    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.resumed == [] and team["blocked"] is True
