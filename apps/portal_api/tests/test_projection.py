from datetime import timedelta

import httpx
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.models import ApiToken, Department, Employee, TokenStatus
from portal_api.projection import issue_key, reconcile_pending_tokens


async def test_reconcile_cleans_orphan_keys(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    idp: FakeIdP,
    client: httpx.AsyncClient,
) -> None:
    h = idp.headers("admin", ["platform_admin"])
    dept = (await client.post("/api/v1/departments", json={"name": "研发部"}, headers=h)).json()
    await client.post(
        f"/api/v1/departments/{dept['id']}/employees",
        json={"idp_subject": "a", "display_name": "A"},
        headers=h,
    )
    admin = litellm.admin()
    async with sessionmaker() as session, session.begin():
        department = await session.get(Department, dept["id"])
        employee = await session.scalar(select(Employee))
        assert department and employee
        crashed = ApiToken(
            department_id=department.id, employee_id=employee.id, alias="crashed", models=[]
        )
        never_sent = ApiToken(
            department_id=department.id, employee_id=employee.id, alias="lost", models=[]
        )
        session.add_all([crashed, never_sent])
    # 模拟：LiteLLM 已签发，但门户回写前进程崩溃
    await issue_key(admin, crashed)
    assert len(litellm.keys) == 1

    assert await reconcile_pending_tokens(sessionmaker, admin, older_than=timedelta(hours=1)) == 0
    assert await reconcile_pending_tokens(sessionmaker, admin, older_than=timedelta(0)) == 2
    assert litellm.keys == {}
    async with sessionmaker() as session:
        statuses = (await session.scalars(select(ApiToken.status))).all()
    assert statuses == [TokenStatus.FAILED, TokenStatus.FAILED]
    report = (await client.get("/api/v1/audit/verify", headers=h)).json()
    assert report["ok"] and report["checked"] == 4
