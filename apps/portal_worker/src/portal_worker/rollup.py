"""用量日汇总（成本分摊报表的预聚合，方案 5.15）。

usage_event 是至少一次投递、按 call_id 合并去重的明细表，插入触发的物化视图会把重复投递
算两遍，所以不用物化视图，而是周期性地从 ``usage_event FINAL`` 重算最近若干天、整组写入
usage_daily（ReplacingMergeTree，同一维度键保留最新一次计算）。重算幂等，结果精确。

迟到超过重算窗口的事件不会进入汇总，可用 ``python -m portal_worker rollup-usage --since``
手工回补。
"""

import asyncio
import contextlib
import logging
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from gw_contracts.clickhouse import ClickHouse

logger = logging.getLogger("portal_worker.rollup")

_ROLLUP_SQL = """
INSERT INTO usage_daily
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
    now64(3)
FROM usage_event FINAL
WHERE occurred_at >= toDateTime({since:Date}, {tz:String})
  AND occurred_at < toDateTime({until:Date}, {tz:String})
GROUP BY day, principal_kind, principal_id, project_id, token_id, model, channel_id
SETTINGS async_insert = 0
"""


async def rollup(ch: ClickHouse, since: date, until: date, tz: str) -> None:
    """重算 [since, until) 各日（按 tz 切日）的汇总。"""
    ZoneInfo(tz)  # 无效时区尽早报错
    await ch.command(
        _ROLLUP_SQL,
        params={"since": since.isoformat(), "until": until.isoformat(), "tz": tz},
    )


def recent_window(tz: str, days: int, now: datetime | None = None) -> tuple[date, date]:
    """含今天在内的最近 days 天：[今天 - (days - 1), 明天)。"""
    today = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz)).date()
    return today - timedelta(days=days - 1), today + timedelta(days=1)


async def run_periodic(
    ch: ClickHouse, stop: asyncio.Event, *, tz: str, days: int, interval: float
) -> None:
    """每 interval 秒重算最近 days 天，直到 stop。失败只记日志，下一轮重试。"""
    while not stop.is_set():
        since, until = recent_window(tz, days)
        try:
            await rollup(ch, since, until, tz)
        except Exception:
            logger.exception("usage rollup %s..%s failed; will retry", since, until)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), interval)
