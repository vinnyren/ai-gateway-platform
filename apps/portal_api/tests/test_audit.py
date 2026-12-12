import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import audit
from portal_api.audit import GENESIS_HASH, Actor

ACTOR = Actor(subject="alice", realm="staff", request_id="req-1")


async def _append(sm: async_sessionmaker[AsyncSession], i: int) -> None:
    async with sm() as s, s.begin():
        await audit.append(
            s, ACTOR, "department.create", "department", f"d{i}", after={"name": f"部门{i}", "n": i}
        )


async def test_chain_links_rows(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    for i in range(3):
        await _append(sessionmaker, i)
    async with sessionmaker() as s:
        report = await audit.verify_chain(s)
        first_prev = await s.scalar(text("SELECT prev_hash FROM audit_log ORDER BY id LIMIT 1"))
    assert report.ok and report.checked == 3
    assert first_prev == GENESIS_HASH


async def test_concurrent_appends_keep_chain_intact(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    await asyncio.gather(*(_append(sessionmaker, i) for i in range(30)))
    async with sessionmaker() as s:
        report = await audit.verify_chain(s)
    assert report.ok and report.checked == 30


async def test_rolled_back_append_leaves_no_trace(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    await _append(sessionmaker, 1)
    with pytest.raises(RuntimeError):
        async with sessionmaker() as s, s.begin():
            await audit.append(s, ACTOR, "x", "t", "1")
            raise RuntimeError("业务失败，事务回滚")
    await _append(sessionmaker, 2)
    async with sessionmaker() as s:
        report = await audit.verify_chain(s)
    assert report.ok and report.checked == 2


async def test_tampering_is_detected(
    sessionmaker: async_sessionmaker[AsyncSession], database_url: str
) -> None:
    for i in range(3):
        await _append(sessionmaker, i)
    # 模拟拥有超级权限的攻击者：先停用触发器再篡改
    async with sessionmaker() as s, s.begin():
        await s.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_update_delete"))
        await s.execute(text("UPDATE audit_log SET actor = 'mallory' WHERE id = 2"))
    async with sessionmaker() as s:
        report = await audit.verify_chain(s)
    assert not report.ok and report.first_bad_id == 2 and report.checked == 1


async def test_update_rejected_by_database(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    await _append(sessionmaker, 1)
    with pytest.raises(DBAPIError, match="append-only"):
        async with sessionmaker() as s, s.begin():
            await s.execute(text("UPDATE audit_log SET actor = 'mallory'"))
