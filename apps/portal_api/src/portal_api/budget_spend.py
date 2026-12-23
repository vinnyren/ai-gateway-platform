"""预算周期内的金额和完整性。空日也要有已完成的日汇总，才能确认零使用。"""

import uuid
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from gw_contracts.clickhouse import ClickHouse

# 今天允许两个默认汇总间隔。历史日必须已在当地午夜之后重算。
MAX_DELAY = timedelta(minutes=20)

_SPEND_SQL = """
SELECT ids.principal_id AS principal_id,
       sum(d.amount) AS amount, sum(d.n) AS calls,
       sum(d.missing) AS missing, sum(d.unknown) AS unknown,
       toString(maxOrNullIf(m.computed_at, ids.day = {today:Date}
                              AND m.timezone = {tz:String})) AS cutoff,
       countIf(m.timezone != {tz:String} OR NOT m.stream_synced
               OR m.computed_at < toDateTime(ids.day + (ids.day < {today:Date}), {tz:String})
               OR (d.n > 0 AND (d.oldest != m.computed_at OR d.newest != m.computed_at))
               OR e.events != d.n OR e.last_ingested > m.computed_at) AS gaps
FROM (
    SELECT arrayJoin({ids:Array(String)}) AS principal_id, {start:Date} + number AS day
    FROM numbers({days:UInt32})
) AS ids
LEFT JOIN (SELECT * FROM usage_rollup_day FINAL) AS m USING (day)
LEFT JOIN (
    SELECT principal_id, day, sum(cost_micros) AS amount, sum(calls) AS n,
           sum(ifNull(cost_missing_calls, 0)) AS missing,
           sumIf(calls, isNull(cost_missing_calls)) AS unknown,
           min(computed_at) AS oldest, max(computed_at) AS newest
    FROM usage_daily FINAL
    WHERE principal_kind = 'department' AND day BETWEEN {start:Date} AND {today:Date}
      AND principal_id IN {ids:Array(String)}
    GROUP BY principal_id, day
) AS d USING (principal_id, day)
LEFT JOIN (
    SELECT principal_id, toDate(occurred_at, {tz:String}) AS day,
           count() AS events, max(ingested_at) AS last_ingested
    FROM usage_event FINAL
    WHERE principal_kind = 'department' AND principal_id IN {ids:Array(String)}
      AND occurred_at >= toDateTime({start:Date}, {tz:String})
      AND occurred_at < toDateTime({today:Date} + 1, {tz:String})
    GROUP BY principal_id, day
) AS e USING (principal_id, day)
GROUP BY ids.principal_id
SETTINGS join_use_nulls = 0
"""


class PeriodSpend(BaseModel):
    model_config = ConfigDict(frozen=True)
    cost_micros: int
    calls: int
    cost_missing_calls: int
    cost_unknown_calls: int
    computed_at: datetime | None
    synchronized: bool

    @property
    def complete(self) -> bool:
        return self.synchronized and not (self.cost_missing_calls or self.cost_unknown_calls)


async def period_spend(
    ch: ClickHouse,
    departments: Iterable[tuple[uuid.UUID, date]],
    today: date,
    timezone: str = "Asia/Shanghai",
    *,
    now: datetime | None = None,
) -> dict[uuid.UUID, PeriodSpend]:
    by_start: dict[date, list[str]] = defaultdict(list)
    for department_id, start in departments:
        by_start[start].append(str(department_id))
    spend: dict[uuid.UUID, PeriodSpend] = {}
    zone = ZoneInfo(timezone)
    for start, ids in by_start.items():
        rows = await ch.query(
            _SPEND_SQL,
            {
                "start": start.isoformat(),
                "today": today.isoformat(),
                "ids": ids,
                "tz": timezone,
                "days": (today - start).days + 1,
            },
        )
        current = now or datetime.now(UTC)
        end = datetime.combine(today + timedelta(days=1), datetime.min.time(), zone)
        for row in rows:
            cutoff = (
                datetime.fromisoformat(row["cutoff"]).replace(tzinfo=UTC) if row["cutoff"] else None
            )
            minimum = end if current >= end else current - MAX_DELAY
            spend[uuid.UUID(row["principal_id"])] = PeriodSpend(
                cost_micros=int(row["amount"]),
                calls=int(row["calls"]),
                cost_missing_calls=int(row["missing"]),
                cost_unknown_calls=int(row["unknown"]),
                computed_at=cutoff,
                synchronized=not row["gaps"]
                and cutoff is not None
                and minimum <= cutoff <= current,
            )
    return spend
