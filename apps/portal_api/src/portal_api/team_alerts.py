"""持久化网关预算事件。提交审计记录之后才从共享队列删除。"""

import asyncio
import contextlib
import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts import valkey
from gw_contracts.governance import TEAM_SIGNALS
from portal_api import audit
from portal_api.models import AuditLog, Department

log = logging.getLogger(__name__)


class Signal(BaseModel):
    team: UUID
    kind: Literal["threshold", "downgraded", "restored"]
    percent: int = Field(ge=0, le=100)
    spent: int | None = None
    limit: int | None = None
    period: str | None = None
    model: str | None = None
    channel: str | None = None
    request: str | None = None
    priority: int | None = None


class Notice(Signal):
    at: datetime
    id: int


async def recent(session: AsyncSession, team: UUID) -> list[Notice]:
    rows = await session.scalars(
        select(AuditLog)
        .where(AuditLog.resource_type == "team_budget", AuditLog.resource_id == str(team))
        .order_by(AuditLog.id.desc())
        .limit(30)
    )
    return [
        Notice.model_validate({**(row.after or {}), "at": row.occurred_at, "id": row.id})
        for row in rows
    ]


async def deliver(factory: async_sessionmaker[AsyncSession], url: str) -> None:
    async with valkey.connect(url, decode_responses=True) as cache:
        if not await cache.exists(TEAM_SIGNALS):
            return
        async with factory() as session, session.begin():
            if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(902121832)")):
                return
            entries = await cache.xrange(TEAM_SIGNALS, count=100)
            events = [(key, fields) for key, fields in entries or [] if isinstance(key, str)]
            for key, fields in events:
                try:
                    event = Signal.model_validate(fields)
                except ValidationError:
                    log.error("invalid team alert %s", key)
                    continue
                if not await session.get(Department, event.team):
                    log.warning("unknown team in budget event %s", key)
                    continue
                # 提交后进程意外退出，下一次可安全重放。
                ident = "team-budget-" + key
                if await session.scalar(select(AuditLog.id).where(AuditLog.request_id == ident)):
                    continue
                await audit.append(
                    session,
                    audit.Actor("system:budget", "system", request_id=ident),
                    "budget." + event.kind,
                    "team_budget",
                    str(event.team),
                    after=event.model_dump(mode="json"),
                )
        if events:
            await cache.xdel(TEAM_SIGNALS, *(key for key, _ in events))


async def consume(factory: async_sessionmaker[AsyncSession], url: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        delay = 2
        try:
            async with asyncio.timeout(5):
                await deliver(factory, url)
        except Exception:
            log.exception("budget notifications delayed")
            delay = 20
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), delay)
