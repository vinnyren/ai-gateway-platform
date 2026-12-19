"""用量日汇总（成本分摊报表的预聚合，方案 5.15）。

usage_event 是至少一次投递、按含预扣号的排序键去重的明细表，插入触发的物化视图会把重复投递
算两遍，所以不用物化视图，而是周期性地从 ``usage_event FINAL`` 重算最近若干天、整组写入
usage_daily（ReplacingMergeTree，同一维度键保留最新一次计算）。重算幂等，结果精确。

迟到超过重算窗口的事件不会进入汇总，可用 ``python -m portal_worker rollup-usage --since``
手工回补。
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import redis.asyncio as redis

from gw_contracts.billing_state import billing_lag
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import USAGE_STREAM
from portal_worker.stream_sink import DEAD_LETTER_SUFFIX

logger = logging.getLogger("portal_worker.rollup")

_ROLLUP_SQL = """
INSERT INTO usage_daily (day, principal_kind, principal_id, project_id, token_id, employee_id,
    model, channel_id, calls, failed_calls, input_tokens, cache_read_tokens, cache_write_tokens,
    output_tokens, reasoning_tokens, cost_micros, bill_micros, computed_at, cost_missing_calls)
SELECT
    toDate(occurred_at, {tz:String}) AS day,
    principal_kind,
    principal_id,
    project_id,
    token_id,
    any(employee_id),
    model,
    channel_id,
    count(),
    countIf(NOT succeeded),
    sum(input_tokens),
    sum(cache_read_tokens),
    sum(cache_write_tokens),
    sum(output_tokens),
    sum(reasoning_tokens),
    sum(cost_micros),
    sum(ifNull(bill_micros, 0)),
    {run_at:DateTime64(3, 'UTC')},
    countIf(NOT cost_reported)
FROM __SOURCE__
WHERE occurred_at >= toDateTime({since:Date}, {tz:String})
  AND occurred_at < toDateTime({until:Date}, {tz:String})
GROUP BY day, principal_kind, principal_id, project_id, token_id, model, channel_id
SETTINGS async_insert = 0
"""

# 重算后删掉区间内更早一次计算留下的行：其中可能有本次已不存在的分组（例如更改报表时区后，
# 同一调用落到了另一天），只靠 ReplacingMergeTree 覆盖去不掉它们。先写后删，读者不会看到空档。
# 多副本时只等当前副本完成删除（=1）：删除会经 Keeper 复制到其他副本，若等全部副本（=2），
# 一个副本宕机就会让每一轮重算都卡住直至超时。其他副本短暂多出的旧行只是已消失的分组，
# 同一分组的新旧两行由 FINAL 取最新。
_PRUNE_SQL = """
DELETE FROM usage_daily
WHERE day >= {since:Date} AND day < {until:Date}
  AND computed_at < {run_at:DateTime64(3, 'UTC')}
SETTINGS lightweight_deletes_sync = 1
"""


# 归档时明细一部分已移到暂存表。跨表重投按与 ReplacingMergeTree 相同的完整排序键去重；
# 部门事件和旧行的预扣号为空，沿用原来的主体、日期、调用号粒度。
WITH_ARCHIVING = (
    "(SELECT * FROM (SELECT * FROM usage_event FINAL"
    " UNION ALL SELECT * FROM usage_event_archiving FINAL)"
    " LIMIT 1 BY principal_kind, principal_id, toDate(occurred_at), call_id, hold_id)"
)


@dataclass(frozen=True)
class UsageStream:
    client: "redis.Redis"
    group: str
    name: str = USAGE_STREAM

    async def caught_up(self) -> bool:
        """读取进度失败也允许生成报表，但预算决策不能视为零使用。"""
        try:
            if await billing_lag(self.client, self.name, self.group) != 0:
                return False
            pending = await self.client.xpending(self.name, self.group)
            return pending["pending"] == 0 and not await self.client.xlen(
                self.name + DEAD_LETTER_SUFFIX
            )
        except redis.RedisError:
            logger.exception("cannot verify usage stream progress")
            return False


async def rollup(
    ch: ClickHouse,
    since: date,
    until: date,
    tz: str,
    *,
    source: str = "usage_event FINAL",
    stream: UsageStream | None = None,
) -> None:
    """重算 [since, until) 各日（按 tz 切日）的汇总，替换区间内此前的全部汇总行。"""
    ZoneInfo(tz)  # 无效时区尽早报错
    run_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    synced = await stream.caught_up() if stream else False
    params = {"since": since.isoformat(), "until": until.isoformat(), "tz": tz, "run_at": run_at}
    await ch.command(_ROLLUP_SQL.replace("__SOURCE__", source), params=params)
    await ch.command(_PRUNE_SQL, params=params)
    await ch.insert(
        "usage_rollup_day",
        (
            {
                "day": (since + timedelta(days=i)).isoformat(),
                "timezone": tz,
                "computed_at": run_at,
                "stream_synced": synced,
            }
            for i in range((until - since).days)
        ),
    )


def recent_window(tz: str, days: int, now: datetime | None = None) -> tuple[date, date]:
    """含今天在内的最近 days 天：[今天 - (days - 1), 明天)。"""
    today = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz)).date()
    return today - timedelta(days=days - 1), today + timedelta(days=1)


async def run_periodic(
    ch: ClickHouse, stop: asyncio.Event, *, tz: str, days: int, interval: float, stream: UsageStream
) -> None:
    """每 interval 秒重算最近 days 天，直到 stop。失败只记日志，下一轮重试。"""
    while not stop.is_set():
        since, until = recent_window(tz, days)
        try:
            await rollup(ch, since, until, tz, stream=stream)
        except Exception:
            logger.exception("usage rollup %s..%s failed; will retry", since, until)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), interval)
