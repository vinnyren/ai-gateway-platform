"""门户指标：维护任务的运行结果（含对账差额）记入 maintenance_run，并读出为 Prometheus 指标。"""

import asyncio

import pytest
from prometheus_client import REGISTRY

from portal_api import maintenance, metrics
from portal_api.db import make_engine, make_sessionmaker


def _value(name: str, task: str) -> float | None:
    return REGISTRY.get_sample_value(name, {"task": task})


async def _refresh(database_url: str) -> None:
    engine = make_engine(database_url)
    try:
        await metrics.refresh_jobs(make_sessionmaker(engine))
    finally:
        await engine.dispose()


def test_maintenance_run_becomes_metrics(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PORTAL_DATABASE_URL", database_url)
    assert maintenance.main(["reconcile-ledger"]) == 0  # 空账本：零差异
    asyncio.run(_refresh(database_url))
    assert _value("gw_job_last_exit_code", "reconcile-ledger") == 0
    assert _value("gw_reconcile_differences", "reconcile-ledger") == 0
    assert _value("gw_reconcile_difference_micros", "reconcile-ledger") == 0
    success = _value("gw_job_last_success_timestamp_seconds", "reconcile-ledger")
    assert success is not None and success > 0

    async def tamper() -> None:  # 余额缓存与分录不符：对账失败，差额记为偏离量
        engine = make_engine(database_url)
        async with engine.begin() as conn:
            await conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
            await conn.exec_driver_sql(
                "INSERT INTO ledger_account (code, customer_org_id, balance_micros)"
                " VALUES ('platform_revenue', NULL, 700)"
                " ON CONFLICT (code, customer_org_id) DO UPDATE SET balance_micros = 700"
            )
        await engine.dispose()

    asyncio.run(tamper())
    assert maintenance.main(["reconcile-ledger"]) == 1
    asyncio.run(_refresh(database_url))
    assert _value("gw_job_last_exit_code", "reconcile-ledger") == 1
    assert _value("gw_reconcile_differences", "reconcile-ledger") == 1
    # 偏离 700 ＋ 全部科目余额之和 700
    assert _value("gw_reconcile_difference_micros", "reconcile-ledger") == 1_400
    # 失败不推进最近成功时间
    assert _value("gw_job_last_success_timestamp_seconds", "reconcile-ledger") == success
