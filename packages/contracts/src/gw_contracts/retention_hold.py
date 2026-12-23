"""门户与归档任务共用的保全范围。清理从读取范围到执行删除持有共享锁。"""

from datetime import date

from sqlalchemy import BigInteger, Column, Date, MetaData, String, Table, Uuid, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

holds = Table(
    "retention_hold",
    MetaData(),
    Column("id", BigInteger, primary_key=True),
    Column("kind", String(16), nullable=False),
    Column("principal_id", Uuid, nullable=False),
    Column("since", Date, nullable=False),
    Column("until", Date, nullable=False),
    Column("release_id", BigInteger),
)


async def lock(db: AsyncConnection | AsyncSession, *, write: bool = False) -> None:
    if write:
        await db.execute(text("SELECT pg_advisory_xact_lock(7152, 1)"))
    else:
        await db.execute(text("SELECT pg_advisory_xact_lock_shared(7152, 1)"))


async def protected(session: AsyncSession, kind: str, principal: str, day: date) -> bool:
    await lock(session)
    return (
        await session.scalar(
            select(holds.c.id)
            .where(
                holds.c.release_id.is_(None),
                holds.c.kind == kind,
                holds.c.principal_id.cast(String) == principal,
                holds.c.since <= day,
                holds.c.until >= day,
            )
            .limit(1)
        )
        is not None
    )
