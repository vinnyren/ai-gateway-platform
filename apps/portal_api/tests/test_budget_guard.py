"""部门配额第二层：周期花费超出预算 → 停用 team 并告警；新周期或预算调高后恢复。"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from portal_api.budget_guard import enforce, local_today, period_start
from portal_api.budget_spend import period_spend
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


async def _usage(
    ch: ClickHouse,
    department_id: uuid.UUID,
    day: date,
    cost: int,
    *,
    missing: int | None = None,
    token: str | None = None,
    at: str = "2026-12-16 10:00:00.000",
) -> None:
    row: dict[str, Any] = {
        "principal_kind": "department",
        "principal_id": str(department_id),
        "day": day.isoformat(),
        "project_id": "",
        "token_id": token or f"tok-{uuid.uuid4().hex[:6]}",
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
        "computed_at": at,
        "cost_missing_calls": missing,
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


async def _marker(ch: ClickHouse, day: date, at: str) -> None:
    await ch.insert(
        "usage_rollup_day",
        [
            {
                "day": day.isoformat(),
                "timezone": "Asia/Shanghai",
                "computed_at": at,
                "stream_synced": True,
            }
        ],
    )


async def test_missing_marker_is_not_zero_and_all_days_must_be_covered(ch: ClickHouse) -> None:
    dept = uuid.uuid4()
    now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    days = [(dept, TODAY - timedelta(days=1))]

    async def synced() -> bool:
        return (await period_spend(ch, days, TODAY, now=now))[dept].complete

    empty = (await period_spend(ch, days, TODAY, now=now))[dept]
    assert not empty.complete and empty.computed_at is None
    await _marker(ch, TODAY, "2026-12-16 09:20:00.000")
    await _marker(ch, TODAY - timedelta(days=1), "2026-12-15 15:59:59.000")
    assert not await synced()
    await _marker(ch, TODAY - timedelta(days=1), "2026-12-15 16:00:00.000")
    assert not await synced()
    await _marker(ch, TODAY, "2026-12-16 09:59:00.000")
    confirmed = (await period_spend(ch, days, TODAY, now=now))[dept]
    assert confirmed.complete and confirmed.calls == 0 and confirmed.cost_micros == 0
    assert confirmed.computed_at == now - timedelta(minutes=1)
    assert not (await period_spend(ch, days, TODAY, "UTC", now=now))[dept].complete
    await ch.insert(
        "usage_event",
        [
            {
                "principal_kind": "department",
                "principal_id": str(dept),
                "call_id": "late",
                "occurred_at": "2026-12-15 03:40:00.000",
                "ingested_at": "2026-12-16 09:59:30.000",
                "cost_reported": True,
            }
        ],
    )
    assert not await synced()


async def test_gap_stays_suspended_and_budget_raise_must_cover_previous_spend(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    ch: ClickHouse,
) -> None:
    dept = await _department(client, sessionmaker, "财务部", 100, BudgetPeriod.MONTHLY)
    await _usage(ch, dept, TODAY, 200, token="one", missing=0)
    await _usage(ch, dept, TODAY, 0, token="two", missing=1)
    await _usage(ch, dept, TODAY, 0, token="three")
    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.verification == report.suspended == [dept]
    await _usage(ch, dept, TODAY, 0, token="one", missing=0, at="2026-12-16 10:01:00.000")
    async with sessionmaker() as session, session.begin():
        await session.execute(
            update(Department).where(Department.id == dept).values(budget_micros=150)
        )
    report = await enforce(sessionmaker, litellm.admin(), ch, TODAY)
    assert report.still_suspended == [dept] and not report.resumed
    assert litellm.teams[team_id_for(dept)]["blocked"]
    report = await enforce(sessionmaker, litellm.admin(), ch, date(2027, 1, 1))
    assert report.resumed == [dept] and report.verification == [dept]


async def test_period_reset_cannot_release_again_after_a_new_overrun(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    ch: ClickHouse,
) -> None:
    dept = await _department(client, sessionmaker, "统计部", 100, BudgetPeriod.MONTHLY)
    january = date(2027, 1, 1)
    await _usage(ch, dept, TODAY, 200)
    await _usage(ch, dept, january, 150, token="one")
    assert (await enforce(sessionmaker, litellm.admin(), ch, TODAY)).suspended == [dept]
    assert (await enforce(sessionmaker, litellm.admin(), ch, january)).still_suspended == [dept]
    await _usage(ch, dept, january, 0, token="one", at="2027-01-02 00:00:00.000")
    assert (await enforce(sessionmaker, litellm.admin(), ch, january)).still_suspended == [dept]


async def test_verification_queue_rechecks_without_unblocking_and_rejects_stale_actions(
    report_client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    ch: ClickHouse,
    idp: FakeIdP,
) -> None:
    client = report_client
    dept = await _department(client, sessionmaker, "核查部", 100, BudgetPeriod.DAILY)
    day = local_today("Asia/Shanghai") - timedelta(days=1)
    initial = (datetime.now(UTC) - timedelta(seconds=5)).strftime("%Y-%m-%d %H:%M:%S.000")
    await _usage(ch, dept, day, 200, token="known", at=initial, missing=0)
    await _usage(ch, dept, day, 0, token="missing", at=initial, missing=1)
    await _usage(ch, dept, day, 0, token="unknown", at=initial)
    await enforce(sessionmaker, litellm.admin(), ch, day)
    path = "/api/v1/reports/budget-checks"
    finance = idp.headers("reviewer", ["finance"])
    auditor = idp.headers("reader", ["auditor"])
    assert (await client.get(path, headers=idp.headers("d", ["dept_admin"]))).status_code == 403
    [task] = (await client.get(path, headers=auditor)).json()
    assert task["suspended"] and not task["resolved"]
    assert task["usage"]["cost_missing_calls"] == task["usage"]["cost_unknown_calls"] == 1
    assert task["usage"]["cost_micros"] == 200
    await enforce(sessionmaker, litellm.admin(), ch, day)
    assert (await client.get(path, headers=finance)).json() == [task]
    url = f"{path}/{task['id']}/verify"
    payload = {"note": "等待明细补报"}
    assert (await client.post(url, headers=auditor, json=payload)).status_code == 403
    assert (await client.post(url, headers=finance, json={"note": " "})).status_code == 422
    checked = (await client.post(url, headers=finance, json=payload)).json()
    assert not checked["resolved"] and checked["note"] == payload["note"]
    assert (await client.post(url, headers=finance, json=payload)).status_code == 409
    at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.000")
    for token in ("known", "missing", "unknown"):
        await _usage(ch, dept, day, 0, token=token, at=at, missing=0)
        await ch.insert(
            "usage_event",
            [
                {
                    "principal_kind": "department",
                    "principal_id": str(dept),
                    "call_id": token,
                    "occurred_at": f"{day} 02:00:00.000",
                    "ingested_at": initial,
                    "cost_reported": True,
                }
            ],
        )
    await _marker(ch, day, at)
    url = f"{path}/{checked['id']}/verify"
    resolved = (await client.post(url, headers=finance, json={"note": "已补齐"})).json()
    assert resolved["resolved"] and resolved["usage"]["synchronized"]
    assert await _suspended(sessionmaker, dept)
    assert (await client.get(path, headers=finance)).json() == []
    assert (await enforce(sessionmaker, litellm.admin(), ch, day)).resumed == [dept]
