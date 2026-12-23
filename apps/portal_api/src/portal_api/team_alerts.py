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
        # XDEL 清空后流仍存在。空队列无需再开启数据库事务和获取锁。
        if not await cache.xlen(TEAM_SIGNALS):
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
                entry = await audit.append(
                    session,
                    audit.Actor("system:budget", "system", request_id=ident),
                    "budget." + event.kind,
                    "team_budget",
                    str(event.team),
                    after=event.model_dump(mode="json"),
                )
                if event.kind == "threshold":
                    # 值班箱跨部门可见。只送达阈值和审计号，金额、主体与路由留在授权页面。
                    level = "P1" if event.percent >= 95 else "P2" if event.percent >= 85 else "P3"
                    await session.execute(
                        text("SELECT dispatch_duty('team_budget',:event,:level,:summary)"),
                        {
                            "event": ident,
                            "level": level,
                            "summary": f"团队预算已达 {event.percent}% · 审计 #{entry.id}",
                        },
                    )
        if events:
            await cache.xdel(TEAM_SIGNALS, *(key for key, _ in events))


async def consume(factory: async_sessionmaker[AsyncSession], url: str, stop: asyncio.Event) -> None:
    retry = 1
    while not stop.is_set():
        try:
            async with asyncio.timeout(5):
                await deliver(factory, url)
            delay = 2
            retry = 1
        except Exception:
            # 事务提交后丢失确认可以按流 ID 重放。短暂故障先快速重试，持续故障再退避。
            delay = retry
            retry = min(retry * 2, 20)
            log.exception("budget notifications delayed, retry in %s seconds", delay)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), delay)
