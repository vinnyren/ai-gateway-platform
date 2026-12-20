"""网关已发布额度的执行快照。金额包括在途预留，不展示凭据或来源 IP。"""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import valkey
from gw_contracts.admission import AdmissionLimits
from gw_contracts.governance import Ceiling
from portal_api.models import ApiToken, Department, Project, TokenStatus


class Subject(BaseModel):
    level: Literal["team", "project", "key"]
    id: uuid.UUID
    name: str
    parent: uuid.UUID | None = None
    project: uuid.UUID | None = None


class CapUsage(BaseModel):
    cap: Ceiling
    used: int


class LimitsSnapshot(BaseModel):
    targets: list[Subject]
    counters: list[CapUsage] | None = None
    events: list[tuple[datetime, str, str, str]] = []
    matched: int = 0
    unassigned: int = 0


async def targets(session: AsyncSession) -> list[Subject]:
    teams = list(await session.scalars(select(Department).order_by(Department.name)))
    labels = {t.id: t.name for t in teams}
    data = [Subject(level="team", id=t.id, name=t.name, parent=t.parent_id) for t in teams]
    for p in await session.scalars(select(Project).order_by(Project.name)):
        data.append(
            Subject(
                level="project",
                id=p.id,
                name=labels[p.department_id] + " / " + p.name,
                parent=p.department_id,
            )
        )
    q = (
        select(ApiToken)
        .where(ApiToken.department_id.is_not(None), ApiToken.status == TokenStatus.ACTIVE)
        .order_by(ApiToken.alias)
    )
    for t in await session.scalars(q):
        data.append(
            Subject(
                level="key",
                id=t.id,
                name=(labels[t.department_id] if t.department_id else "")
                + " / "
                + t.alias
                + " · "
                + str(t.id)[-6:],
                parent=t.department_id,
                project=t.project_id,
            )
        )
    return data


async def snapshot(session: AsyncSession, url: str, limits: AdmissionLimits) -> LimitsSnapshot:
    board = LimitsSnapshot(targets=await targets(session))
    caps = list(limits.ceilings) + [
        Ceiling(level="project", subject=c.project, period="day", micros=c.daily_micros)
        for c in limits.projects
    ]
    try:
        async with asyncio.timeout(0.8), valkey.connect(url) as client:
            now = datetime.fromtimestamp(int((await client.time())[0]), UTC)
            rollup = "gw:attribution:" + now.astimezone(ZoneInfo("Asia/Shanghai")).strftime(
                "%Y%m%d"
            )
            pipe = client.pipeline(transaction=False)
            for cap in caps:
                pipe.hget(cap.key(now), "spent")
            pipe.hmget(rollup, ["allowed", "attribution_required"])
            pipe.lrange("gw:access:recent", 0, 199)
            result = await pipe.execute()
            board.matched, board.unassigned = [int(m or 0) for m in result[-2]]
            for raw in result[-1]:
                ts, tid, region, reason = json.loads(raw)
                if now.timestamp() - 86400 <= ts <= now.timestamp():
                    board.events.append(
                        (datetime.fromtimestamp(ts, UTC), str(uuid.UUID(tid)), region, reason)
                    )
            board.counters = [
                CapUsage(cap=c, used=int(n or 0)) for c, n in zip(caps, result[:-2], strict=True)
            ]
    except Exception:
        logging.getLogger(__name__).warning("gateway budget snapshot unavailable")
    return board
