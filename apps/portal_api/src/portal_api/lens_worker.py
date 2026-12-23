"""定时调查。可作为独立进程运行，或由 CronJob 调用 --once。"""

import argparse
import asyncio
import logging

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse
from portal_api import audit
from portal_api.db import make_engine, make_sessionmaker
from portal_api.lens_review import LensReview, investigate
from portal_api.settings import Settings

logger = logging.getLogger(__name__)


async def tick(session: AsyncSession, ch: ClickHouse) -> bool:
    job = (
        (
            await session.execute(
                text("""
        SELECT id,hours,slow_ms,model FROM lens_schedule
        WHERE enabled AND next_run<=now() ORDER BY next_run,id LIMIT 1 FOR UPDATE SKIP LOCKED
    """)
            )
        )
        .mappings()
        .first()
    )
    if job is None:
        return False
    job_id = job["id"]
    actor = audit.Actor("lens-worker", "system")
    try:
        async with session.begin_nested():
            report = await investigate(
                session,
                ch,
                LensReview.model_validate({k: job[k] for k in ("hours", "model", "slow_ms")}),
                actor=actor,
                schedule_id=job_id,
            )
        await session.execute(
            text("""
            UPDATE lens_schedule SET next_run=now()+make_interval(hours=>hours),
                last_failure=NULL WHERE id=:id
        """),
            {"id": job_id},
        )
        await audit.append(
            session,
            actor,
            "lens.scheduled",
            "lens_schedule",
            str(job_id),
            after={"investigation": report.id, "reviewed": report.reviewed},
        )
    except HTTPException as exc:
        await session.execute(
            text("""
            UPDATE lens_schedule SET next_run=now()+interval '5 minutes',last_failure=now()
            WHERE id=:id
        """),
            {"id": job_id},
        )
        await audit.append(
            session,
            actor,
            "lens.failed",
            "lens_schedule",
            str(job_id),
            after={"status": exc.status_code},
        )
        logger.error("Lens investigation failed schedule=%s status=%s", job_id, exc.status_code)
    await session.commit()
    return True


async def run(once: bool) -> None:
    settings = Settings()
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    ch = ClickHouse.create(
        settings.clickhouse_url,
        settings.clickhouse_database,
        settings.clickhouse_user,
        settings.clickhouse_password.get_secret_value(),
    )
    try:
        while True:
            async with sessions() as session:
                if await tick(session, ch):
                    continue
            if once:
                return
            await asyncio.sleep(30)
    finally:
        await ch.aclose()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    asyncio.run(run(parser.parse_args().once))
