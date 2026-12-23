"""只通过内控报表权限读取，部门范围变化后不能从订阅绕过。"""

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from portal_api import audit, cost_report, showback
from portal_api.cost_report import Dimension

Cadence = Literal["week", "month"]


class Inbox(BaseModel):
    subscribed: bool
    due: date | None = None
    delivered: datetime | None = None
    report: showback.Showback | None = None


def identity(actor: audit.Actor, department: uuid.UUID, cadence: Cadence) -> dict[str, Any]:
    return {"dept": department, "realm": actor.realm, "who": actor.subject, "cadence": cadence}


SCOPE = "department_id=:dept AND realm=:realm AND subject=:who AND cadence=:cadence"


async def read(db: AsyncSession, scope: dict[str, Any]) -> Inbox:
    row = (
        (
            await db.execute(
                text("SELECT due,delivered,report FROM cost_inbox WHERE " + SCOPE), scope
            )
        )
        .mappings()
        .first()
    )
    return Inbox(subscribed=True, **row) if row else Inbox(subscribed=False)


async def produce(
    db: AsyncSession, ch: ClickHouse, dept: uuid.UUID, cadence: Cadence, today: date, zone: str
) -> None:
    prior, start, due = showback.periods(today, cadence)
    before = showback.periods(prior, cadence)[0]

    async def costs(dim: Dimension, previous: bool = False) -> cost_report.CostReport:
        return await cost_report.department_costs(
            ch, db, before if previous else prior, prior if previous else start, dim, dept
        )

    report = await showback.analyze(
        db,
        await costs(Dimension.PROJECT, True),
        await costs(Dimension.PROJECT),
        await costs(Dimension.MODEL),
        await costs(Dimension.TOKEN),
        timezone=zone,
        discount=20,
        today=today,
    )
    await db.execute(
        text("""UPDATE cost_inbox SET report=CAST(:report AS jsonb),due=:due,
        delivered=now() WHERE department_id=:dept AND cadence=:cadence AND due<=:today"""),
        {
            "dept": dept,
            "cadence": cadence,
            "today": today,
            "due": due,
            "report": report.model_dump_json(),
        },
    )


async def publish(
    factory: async_sessionmaker[AsyncSession], ch: ClickHouse, today: date, zone: str
) -> int:
    async with factory() as db:
        work = (
            await db.execute(
                text("""SELECT department_id,cadence FROM cost_inbox
            WHERE due<=:today GROUP BY department_id,cadence ORDER BY min(due),department_id
            LIMIT 100"""),
                {"today": today},
            )
        ).all()
    for dept, cadence in work:
        async with factory() as db, db.begin():
            await produce(db, ch, dept, cadence, today, zone)
    return len(work)
