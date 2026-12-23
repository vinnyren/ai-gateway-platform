"""离线形态验证。在纯状态转换上禁止任何 socket，数据库测试核对独立权限和审计边界。"""

import asyncio
import socket
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api.models import ApiToken, AuditLog, Channel
from portal_api.offline_lab import Action, LabInput, LabResult, LabState, transition

PATH = "/api/v1/operations/offline-lab"


def test_local_states_have_no_network_or_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    def deny(*args: Any, **kwargs: Any) -> None:
        pytest.fail("合成实验不允许外部访问")

    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    s = LabState()

    def step(op: Action) -> LabResult:
        nonlocal s
        result = transition(s, LabInput(revision=0, action=op, allowance=2))
        s = result.state
        return result

    assert step("new").state.marker == "INVALID-LAB-1"
    assert not step("run").passed
    assert step("verify").passed
    assert step("run").passed
    assert step("run").state.paused
    assert not step("run").passed and s.spent == 2
    assert step("advance").state.spent == 0 and not s.verified
    assert step("fault").passed and not step("verify").passed
    assert step("recover").passed and step("verify").passed
    assert step("drift").passed and not step("verify").passed
    assert s.status == "quarantined"
    assert not step("recover").passed and not step("new").passed
    assert step("retire").state.affected == 2
    assert step("new").state.generation == 2
    assert step("invalidate").state.status == "invalid"
    assert not step("verify").passed
    assert step("retire").passed and step("new").passed
    assert not step("reject").passed and not step("run").passed


async def test_permission_revision_and_real_data_isolation(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    first = {"revision": 0, "action": "new", "allowance": 2}
    for headers in (
        idp.customer_headers("admin"),
        idp.headers("ops", ["operations"]),
        idp.headers("audit", ["auditor"]),
    ):
        assert (await client.get(PATH, headers=headers)).status_code == 403
        assert (await client.post(PATH, json=first, headers=headers)).status_code == 403
    for extra in (
        {"token": "invalid"},
        {"target": "forbidden"},
        {"fixture": "other"},
        {"allowance": 9999},
    ):
        assert (await client.post(PATH, headers=admin, json=first | extra)).status_code == 422

    async def snapshot() -> list[int]:
        async with sessionmaker() as session:
            return [
                int(await session.scalar(select(func.count()).select_from(table)) or 0)
                for table in (ApiToken, Channel)
            ]

    before = await snapshot()
    created = await asyncio.gather(
        *(client.post(PATH, headers=admin, json=first) for _ in range(2))
    )
    assert sorted(r.status_code for r in created) == [200, 409]
    state = (await client.get(PATH, headers=admin)).json()
    assert state["state"]["marker"] == "INVALID-LAB-1"
    for action in ("verify", "run", "reject", "retire"):
        r = await client.post(
            PATH, headers=admin, json={"revision": state["revision"], "action": action}
        )
        assert r.status_code == 200, r.text
        state = r.json()
    assert state["state"]["status"] == "retired" and state["state"]["affected"] == 1
    assert before == await snapshot()
    async with sessionmaker() as session:
        rows = list(
            await session.scalars(
                select(AuditLog).where(AuditLog.resource_type == "offline_synthetic_lab")
            )
        )
        assert len(rows) == 5 and all(r.resource_id == "INVALID-LAB-1" for r in rows)
