"""每日按已建档渠道创建抽检。演练在内存执行，正式任务等待授权采集的证据。"""

import asyncio
import logging
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.plans import BILLING_TZ
from portal_api import audit
from portal_api.db import make_engine, make_sessionmaker
from portal_api.models import AuditLog, Channel, ChannelStatus
from portal_api.probes import collector, service
from portal_api.settings import Settings

logger = logging.getLogger(__name__)
SYSTEM = audit.Actor("system:probe-schedule", "system")


async def schedule(
    factory: async_sessionmaker[AsyncSession], at: datetime, settings: Settings | None = None
) -> int:
    """渠道行锁和账期日共同防止重复执行。版本变化后必须由管理员重建档案。"""
    async with factory() as session:
        ids = list(
            await session.scalars(
                select(AuditLog.resource_id)
                .where(
                    AuditLog.resource_type == service.RESOURCE, AuditLog.action == "probe.profile"
                )
                .distinct()
            )
        )
    failures = 0
    for key in ids:
        try:
            async with factory() as session, session.begin():
                channel = await session.get(Channel, uuid.UUID(key), with_for_update=True)
                if not channel or channel.status != ChannelStatus.ACTIVE:
                    continue
                state = await service.board(session, channel, at)
                if not state.profile:
                    old = next(e for e in state.history if e.kind == "profile")
                    if (
                        not old.sandbox
                        or old.version != channel.upstream_model
                        or old.model != channel.model
                    ):
                        logger.warning("probe profile expired for channel %s", key)
                        failures += 1
                        continue
                    await service.profile(
                        session,
                        SYSTEM,
                        channel,
                        state,
                        service.ProfileIn(revision=state.revision, note="演练题集按月轮换"),
                        at,
                        rotation=True,
                    )
                    state = await service.board(session, channel, at)
                if any(e.due == at.date() for e in state.history):
                    continue
                job = await service.run(
                    session,
                    SYSTEM,
                    channel,
                    state,
                    service.ProbeRunIn(revision=state.revision, note="定时抽检", scenario="normal"),
                    at,
                    scheduled=True,
                )
                remote = bool(state.profile and not state.profile.sandbox)
            if remote and settings:
                await collector.dispatch(factory, settings, uuid.UUID(key), job, SYSTEM)
        except Exception:
            failures += 1
            logger.exception("probe schedule failed for %s", key)
    return failures


async def main() -> int:
    settings = Settings()
    engine = make_engine(settings.database_url)
    try:
        return int(
            bool(await schedule(make_sessionmaker(engine), datetime.now(BILLING_TZ), settings))
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
