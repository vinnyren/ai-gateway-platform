"""worker 指标：Streams 积压采样、消费计数与死信、价目偏差判定、定时任务运行结果记录。"""

from datetime import UTC, datetime, timedelta
from typing import Any

import redis.asyncio as redis
from prometheus_client import REGISTRY
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts import job_runs
from portal_worker import metrics
from portal_worker.stream_sink import StreamSink


def _value(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


class _Echo(StreamSink[str]):
    def parse(self, raw: str) -> str:
        if raw == "poison":
            raise ValueError("bad")
        return raw

    async def write(self, items: list[str]) -> int:
        return len(items)


async def test_backlog_written_and_dead_letters(valkey: "redis.Redis", stream: str) -> None:
    sink = _Echo(valkey, stream=stream, group="g", consumer="c1")
    # 计数器在消费前就以 0 出现，告警的 increase() 才看得到第一条死信
    for name in ("written", "failures", "dead_letters"):
        sample = REGISTRY.get_sample_value(f"gw_stream_{name}_total", {"stream": stream})
        assert sample == 0.0
    await sink.ensure_group()
    for body in ("a", "b", "poison", "c"):
        await valkey.xadd(stream, {"event": body})
    await metrics.sample_backlog(valkey, [stream, "no_such_stream"], "g")
    assert (_value("gw_stream_lag", stream=stream), _value("gw_stream_pending", stream=stream)) == (
        4,
        0,
    )

    # 读走两条不确认：pending 2，lag 2
    await valkey.xreadgroup("g", "other", {stream: ">"}, count=2)
    await metrics.sample_backlog(valkey, [stream], "g")
    assert (_value("gw_stream_lag", stream=stream), _value("gw_stream_pending", stream=stream)) == (
        2,
        2,
    )

    assert await sink.poll_once() == 1  # c 写入；poison 进死信
    assert _value("gw_stream_written_total", stream=stream) == 1
    assert _value("gw_stream_dead_letters_total", stream=stream) == 1
    await metrics.sample_backlog(valkey, [stream], "g")
    assert _value("gw_stream_lag", stream=stream) == 0
    await valkey.delete(stream, stream + ":dead")


def test_cost_deviation_threshold() -> None:
    compared, deviated = _value("gw_cost_compared_total"), _value("gw_cost_deviation_total")
    metrics.compare_cost(1_040, 1_000)  # 4%：不算偏差
    metrics.compare_cost(1_060, 1_000)  # 6%
    metrics.compare_cost(2, 0)  # response_cost 为 0 时容差 1 微元
    assert _value("gw_cost_compared_total") == compared + 3
    assert _value("gw_cost_deviation_total") == deviated + 2


async def test_job_runs_keep_last_success(portal_db: AsyncEngine) -> None:
    t0 = datetime(2026, 12, 17, 1, tzinfo=UTC)
    await job_runs.record(
        portal_db,
        "reconcile-ledger",
        started_at=t0,
        finished_at=t0 + timedelta(seconds=5),
        exit_code=0,
        findings=job_runs.Findings(0, 0),
    )
    t1 = t0 + timedelta(hours=1)
    await job_runs.record(
        portal_db,
        "reconcile-ledger",
        started_at=t1,
        finished_at=t1 + timedelta(seconds=5),
        exit_code=1,
        findings=job_runs.Findings(2, 1_500),
    )
    await job_runs.record(portal_db, "archive-usage", started_at=t1, finished_at=t1, exit_code=0)
    async with portal_db.connect() as conn:
        runs: dict[str, Any] = {run.task: run for run in await job_runs.load_all(conn)}
    ledger = runs["reconcile-ledger"]
    # 失败不覆盖上一次成功时间：停摆告警看的是它
    assert (ledger.exit_code, ledger.last_success_at, ledger.finished_at) == (
        1,
        t0 + timedelta(seconds=5),
        t1 + timedelta(seconds=5),
    )
    assert (ledger.differences, ledger.difference_micros) == (2, 1_500)
    archive = runs["archive-usage"]
    assert (archive.differences, archive.difference_micros, archive.last_success_at) == (
        None,
        None,
        t1,
    )


async def test_recording_failure_does_not_raise(portal_db: AsyncEngine) -> None:
    async with portal_db.begin() as conn:
        await conn.exec_driver_sql("DROP TABLE maintenance_run")
    now = datetime.now(UTC)
    await job_runs.record(portal_db, "x", started_at=now, finished_at=now, exit_code=0)
