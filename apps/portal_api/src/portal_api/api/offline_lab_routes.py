"""离线实验单独授权和留痕。状态只写入专用审计记录，不更新真实渠道或账号。"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select, text

from portal_api import audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.models import AuditLog
from portal_api.offline_lab import LabCheck, LabInput, LabResult, LabState, checks, transition

RESOURCE = "offline_synthetic_lab"
LATEST = select(AuditLog).where(AuditLog.resource_type == RESOURCE).order_by(AuditLog.id.desc())


async def _access(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限获授权的内部实验人员")
    await require(request, session, principal, None, "maintenance", "read")
    await require(request, session, principal, None, "channel", "manage_experiment")


router = APIRouter(prefix="/api/v1/operations/offline-lab", dependencies=[Depends(_access)])


class LabLog(BaseModel):
    revision: int
    at: datetime
    message: str
    passed: bool
    marker: str


class LabBoard(BaseModel):
    revision: int
    state: LabState
    checks: list[LabCheck]
    history: list[LabLog]


@router.get("")
async def read(session: SessionDep) -> LabBoard:
    records = list(await session.scalars(LATEST.limit(30)))
    history = []
    state = LabState()
    for i, row in enumerate(records):
        result = LabResult.model_validate(row.after)
        if i == 0:
            state = result.state
        history.append(
            LabLog(
                revision=row.id,
                at=row.occurred_at,
                message=result.message,
                passed=result.passed,
                marker=result.state.marker,
            )
        )
    return LabBoard(
        revision=records[0].id if records else 0, state=state, checks=checks(state), history=history
    )


@router.post("")
async def perform(change: LabInput, session: SessionDep, actor: ActorDep) -> LabBoard:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('portal.offline_synthetic_lab'))")
    )
    row = await session.scalar(LATEST.limit(1))
    if (row.id if row else 0) != change.revision:
        raise HTTPException(409, "实验版本已变化，请重新读取状态")
    previous = LabResult.model_validate(row.after).state if row else LabState()
    result = transition(previous, change)
    await audit.append(
        session,
        actor,
        "offline_lab." + change.action,
        RESOURCE,
        result.state.marker,
        before={"revision": change.revision},
        after=result.model_dump(mode="json"),
        note="本地合成实验 · " + result.message,
    )
    await session.commit()
    return await read(session)
