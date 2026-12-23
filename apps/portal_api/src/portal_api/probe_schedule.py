"""每日按已建档渠道创建抽检。演练在内存执行，正式任务等待授权采集的证据。"""

import asyncio
import logging
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.plans import BILLING_TZ
from portal_api import audit, channels
from portal_api.db import make_engine, make_sessionmaker
from portal_api.models import AuditLog, Channel, ChannelStatus
from portal_api.probes import collector, service
from portal_api.settings import Settings

logger = logging.getLogger(__name__)
SYSTEM = audit.Actor("system:probe-schedule", "system")


async def schedule(
    factory: async_sessionmaker[AsyncSession],
    at: datetime,
    settings: Settings | None = None,
    *,
    admin: LiteLLMAdmin | None = None,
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
        reconcile = False
        try:
            async with factory() as session, session.begin():
                channel = await session.get(Channel, uuid.UUID(key), with_for_update=True)
                if not channel or channel.status != ChannelStatus.ACTIVE:
                    continue
                state = await service.board(session, channel, at)
                latest = next(e for e in state.history if e.kind == "profile")
                reconcile = not latest.sandbox
                if not state.profile:
                    if (
                        not latest.sandbox
                        or latest.version != channel.upstream_model
                        or latest.model != channel.model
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
                if state.profile and any(
                    e.profile_id == state.profile.id and e.due == at.date() for e in state.history
                ):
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
        finally:
            # 过期、已有当日任务、采集失败也要检查准入。失败后重跑只重试同步，不重复采样。
            if reconcile and admin is not None:
                try:
                    error = await channels.project(
                        factory, admin, None, uuid.UUID(key), withdraw_only=True
                    )
                    if error:
                        logger.error("probe withdrawal not confirmed for %s", key)
                        failures += 1
                except Exception:
                    failures += 1
                    logger.exception("probe withdrawal failed for %s", key)
    return failures


async def run_task(
    factory: async_sessionmaker[AsyncSession],
    at: datetime,
    settings: Settings,
    *,
    queue_only: bool = False,
) -> int:
    admin = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    try:
        return int(bool(await schedule(factory, at, None if queue_only else settings, admin=admin)))
    finally:
        await admin.aclose()


async def main() -> int:
    settings = Settings()
    engine = make_engine(settings.database_url)
    try:
        return await run_task(make_sessionmaker(engine), datetime.now(BILLING_TZ), settings)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
