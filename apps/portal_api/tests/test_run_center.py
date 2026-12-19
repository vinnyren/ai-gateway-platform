"""后台任务权限、定时上报、重试与审计。"""

import asyncio
from datetime import date, datetime

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import maintenance, run_center
from portal_api.models import AuditLog
from portal_api.settings import Settings

URL = "/api/v1/operations/tasks"
Sessions = async_sessionmaker[AsyncSession]


async def seed(sessions: Sessions, task: str = "reconcile-ledger", code: int = 1) -> int:
    async with sessions.begin() as session:
        await session.execute(
            text("""
            INSERT INTO maintenance_run (task,started_at,finished_at,exit_code)
            VALUES (:name,'2026-01-01 17:00:00+00',now(),:code)
            ON CONFLICT (task) DO UPDATE SET exit_code=excluded.exit_code
        """),
            {"name": task, "code": code},
        )
        return int(
            (
                await session.execute(
                    text("SELECT max(id) FROM maintenance_history WHERE task=:name"), {"name": task}
                )
            ).scalar_one()
        )


async def test_roles_and_history(
    client: httpx.AsyncClient, sessionmaker: Sessions, idp: FakeIdP
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    viewer = idp.headers("auditor", ["auditor"])
    run_id = await seed(sessionmaker, "shred-content")
    assert (await client.get(URL)).status_code == 401
    assert (await client.get(URL, headers=idp.headers("user", []))).status_code == 403
    status = (await client.get(URL, headers=viewer)).json()
    assert {row["task"] for row in status} == set(run_center.TASKS)
    shred = next(row for row in status if row["task"] == "shred-content")
    assert shred["state"] == "failed" and not shred["retryable"]
    for actor, name in [(admin, "shred-content"), (viewer, "reconcile-ledger")]:
        r = await client.post(
            f"{URL}/{name}/retry", headers=actor, json={"run_id": run_id, "note": "复查"}
        )
        assert r.status_code == 403
    assert (await client.get(f"{URL}/invalid/history", headers=viewer)).status_code == 404
    async with sessionmaker.begin() as s:
        await s.execute(
            text("""
          DO $$ BEGIN FOR n IN 1..204 LOOP
          UPDATE maintenance_run SET exit_code=n WHERE task='shred-content';
          END LOOP; END $$""")
        )
        assert await s.scalar(text("SELECT count(*) FROM maintenance_history")) == 200
        assert not any(row.group == "内控" for row in await run_center.overview(s, False))
    history = (await client.get(f"{URL}/shred-content/history?limit=2", headers=admin)).json()
    assert [r["exit_code"] for r in history] == [204, 203]


async def test_retry_once_and_audited(
    client: httpx.AsyncClient, sessionmaker: Sessions, idp: FakeIdP, database_url: str
) -> None:
    run_id = await seed(sessionmaker)
    path = f"{URL}/reconcile-ledger/retry"
    admin = idp.headers("admin", ["platform_admin"])
    body = {"run_id": run_id, "note": "复核差异"}
    assert (await client.post(path, headers=admin, json={**body, "note": " "})).status_code == 422
    responses = await asyncio.gather(
        *(client.post(path, headers=admin, json=body) for _ in range(2))
    )
    assert sorted(r.status_code for r in responses) == [202, 409]
    assert await maintenance.retry_checks(Settings(database_url=database_url)) == 0
    assert (await client.post(path, headers=admin, json=body)).status_code == 409
    async with sessionmaker() as s:
        item = next(i for i in await run_center.overview(s, True) if i.task == "reconcile-ledger")
        assert item.retry and item.retry.exit_code == 0 and not item.retryable
        assert item.state == "failed"  # 重试不能冒充计划任务恢复
        rows = (await s.scalars(select(AuditLog).order_by(AuditLog.id))).all()
        assert [r.action for r in rows] == ["maintenance.retry", "maintenance.retry_result"]
        assert rows[0].note == "复核差异"


async def test_retry_superseded(
    client: httpx.AsyncClient, sessionmaker: Sessions, idp: FakeIdP
) -> None:
    body = {"run_id": await seed(sessionmaker), "note": "复查"}
    admin = idp.headers("admin", ["platform_admin"])
    assert (await client.post(f"{URL}/reconcile-ledger/retry", headers=admin, json=body)).is_success
    await seed(sessionmaker, code=0)

    async def check(task: str, start: datetime) -> int:
        pytest.fail("已有新结果，不能执行旧任务")

    assert await run_center.process_one(sessionmaker, check) == 0
    async with sessionmaker() as s:
        assert await s.scalar(text("select exit_code from maintenance_retry")) == 2


async def test_payment_day(
    client: httpx.AsyncClient,
    sessionmaker: Sessions,
    idp: FakeIdP,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = {"run_id": await seed(sessionmaker, "reconcile-payments"), "note": "按原账单日复查"}
    admin = idp.headers("admin", ["platform_admin"])
    assert (
        await client.post(f"{URL}/reconcile-payments/retry", headers=admin, json=body)
    ).is_success
    days = []

    async def run(settings: Settings, day: date) -> int:
        days.append(day)
        return 1

    monkeypatch.setattr(maintenance, "reconcile_payments", run)
    assert await maintenance.retry_checks(Settings(database_url=database_url)) == 1
    assert days == [date(2026, 1, 1)]


async def test_incident_idempotence_and_auto_recovery(
    client: httpx.AsyncClient, sessionmaker: Sessions, idp: FakeIdP
) -> None:
    path = "/api/v1/operations/incidents"
    admin = idp.headers("duty", ["platform_admin"])
    viewer = idp.headers("readonly", ["auditor"])
    await seed(sessionmaker)
    await seed(sessionmaker)
    (row,) = (await client.get(path, headers=viewer)).json()
    assert row["occurrences"] == 2 and row["state"] == "警告"
    endpoint = f"{path}/{row['id']}"
    command = {"version": row["version"], "action": "ack", "note": "跟进"}
    assert (await client.post(endpoint, headers=viewer, json=command)).status_code == 403
    assert (await client.post(endpoint, headers=admin, json=command)).status_code == 200
    assert (await client.post(endpoint, headers=admin, json=command)).status_code == 409
    await seed(sessionmaker)
    (current,) = (await client.get(path, headers=admin)).json()
    assert current["owner"] == "duty" and current["state"] == "严重"
    await seed(sessionmaker, code=0)
    (done,) = (await client.get(path, headers=admin)).json()
    assert done["state"] == "已恢复"
    await seed(sessionmaker)
    newer, prior = (await client.get(path, headers=viewer)).json()
    assert newer["owner"] is None and prior["id"] == row["id"]
