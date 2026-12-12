from datetime import timedelta
from typing import Any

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


async def test_reconcile_during_issuance_does_not_leave_live_key(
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

    async def reconcile_meanwhile() -> None:
        assert await reconcile_pending_tokens(sessionmaker, litellm.admin(), timedelta(0)) == 1

    litellm.during_generate = reconcile_meanwhile
    r = await client.post(
        f"/api/v1/departments/{dept['id']}/tokens", json={"alias": "x"}, headers=idp.headers("a")
    )
    assert r.status_code == 409
    assert litellm.keys == {}
    async with sessionmaker() as session:
        assert (await session.scalars(select(ApiToken.status))).all() == [TokenStatus.FAILED]


async def test_reconcile_skips_token_activated_after_selection(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    idp: FakeIdP,
    client: httpx.AsyncClient,
) -> None:
    """对账选出 pending 之后、加锁之前令牌已被激活：不得删除其 key。"""
    h = idp.headers("admin", ["platform_admin"])
    dept = (await client.post("/api/v1/departments", json={"name": "研发部"}, headers=h)).json()
    await client.post(
        f"/api/v1/departments/{dept['id']}/employees",
        json={"idp_subject": "a", "display_name": "A"},
        headers=h,
    )
    admin = litellm.admin()
    async with sessionmaker() as session, session.begin():
        employee = await session.scalar(select(Employee))
        assert employee
        token = ApiToken(
            department_id=employee.department_id, employee_id=employee.id, alias="t", models=[]
        )
        session.add(token)
    issued = await issue_key(admin, token)

    class RacingSessionmaker:
        """第 2 次开会话（对账加锁前）时，先让签发回写抢先激活该令牌。"""

        def __init__(self) -> None:
            self.calls = 0

        def __call__(self) -> Any:
            self.calls += 1
            if self.calls != 2:
                return sessionmaker()
            outer = self

            class Ctx:
                async def __aenter__(self) -> AsyncSession:
                    async with sessionmaker() as s, s.begin():
                        row = await s.get(ApiToken, token.id)
                        assert row
                        row.status = TokenStatus.ACTIVE
                        row.litellm_key_hash = issued.key_hash
                    self.inner = sessionmaker()
                    return await self.inner.__aenter__()

                async def __aexit__(self, *exc: object) -> None:
                    await self.inner.__aexit__(*exc)

            _ = outer
            return Ctx()

    racing = RacingSessionmaker()
    assert await reconcile_pending_tokens(racing, admin, timedelta(0)) == 0  # type: ignore[arg-type]
    assert issued.key_hash in litellm.keys
    async with sessionmaker() as session:
        assert (await session.scalars(select(ApiToken.status))).all() == [TokenStatus.ACTIVE]
