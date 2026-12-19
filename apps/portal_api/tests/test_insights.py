"""模型用量观测的去重、时区、筛选、授权、空样本、脱敏与导出。"""

import csv
import io

import httpx
from portal_fakes import FakeIdP

from gw_contracts.clickhouse import ClickHouse
from portal_api.api.insight_routes import (
    InsightFilters,
    InsightMetrics,
    InsightReport,
    InsightRow,
    _csv,
)

URL = "/api/v1/insights"
RANGE = {"start": "2026-12-02", "end": "2026-12-05"}


def test_csv_preserves_zero_and_missing_values_and_escapes_names() -> None:
    row = InsightRow(model=" @sum(A1)", channel_id="=2", calls=1, duration_p95_ms=0)
    report = InsightReport(
        **InsightFilters.model_validate(RANGE).model_dump(),
        timezone="Asia/Shanghai",
        rows=[row],
        total=InsightMetrics.model_validate(row.model_dump()),
        series=[],
        recent=[],
    )
    _, data, _ = csv.reader(io.StringIO(_csv(report)))
    assert data[:2] == ["' @sum(A1)", "'=2"]
    assert (data[10], data[12], data[14]) == ("", "0.0", "")


async def test_insights_permissions_and_limits(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    for path in (URL, URL + ".csv"):
        for headers in (idp.customer_headers("external"), idp.headers("staff", ["dept_admin"])):
            assert (await client.get(path, headers=headers, params=RANGE)).status_code == 403
        for end in ("2026-12-02", "2027-01-03"):
            r = await client.get(path, headers=admin, params=RANGE | {"end": end})
            assert r.status_code == 422
        assert (await client.get(path, headers=admin, params=RANGE)).status_code == 503


async def test_insights_rollup_and_export(
    report_client: httpx.AsyncClient, idp: FakeIdP, ch: ClickHouse
) -> None:
    h = idp.headers("ops", ["operations"])
    base = {
        "principal_kind": "department",
        "principal_id": "secret-dept",
        "token_id": "secret-token",
        "model": "=rank",
        "channel_id": "a",
        "call_id": "secret-call",
        "occurred_at": "2026-12-01 16:00:00.000",
        "input_tokens": 3,
        "output_tokens": 5,
        "cache_read_tokens": 2,
        "cache_write_tokens": 1,
        "reasoning_tokens": 4,
        "succeeded": True,
        "duration_ms": 101,
        "first_byte_ms": 0,
        "cost_micros": 123,
        "cost_reported": True,
        "usage_source": "upstream",
    }
    failed = base | {
        "call_id": "f",
        "succeeded": False,
        "cost_reported": False,
        "cost_micros": 0,
        "duration_ms": None,
        "first_byte_ms": None,
        "usage_source": "estimated",
    }
    await ch.insert(
        "usage_event",
        [
            base,
            base,
            failed,  # 重投、无耗时的失败记录
            base | {"call_id": "b", "channel_id": "b", "cost_micros": 0},
            base
            | {
                "call_id": "other",
                "model": "other",
                "principal_kind": "customer_org",
                "occurred_at": "2026-12-04 15:59:59.999",
            },
            base | {"call_id": "end", "occurred_at": "2026-12-04 16:00:00.000"},
        ],
    )
    r = await report_client.get(URL, params=RANGE, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"]["calls"] == 4 and body["total"]["cost_samples"] == 3
    assert [x["calls"] for x in body["series"]] == [3, 0, 1]
    assert len(body["rows"]) == 3 and len(body["recent"]) == 4
    assert "secret-" not in r.text and body["recent"][0]["total_tokens"] == 15
    query = RANGE | {"model": "=rank", "channel_id": "a"}
    data = (await report_client.get(URL, params=query, headers=h)).json()
    total = data["total"]
    assert total["calls"] == 2 and total["failed_calls"] == total["estimated_calls"] == 1
    assert total["duration_samples"] == total["first_byte_samples"] == 1
    assert total["duration_p95_ms"] == 101 and total["first_byte_p95_ms"] == 0
    assert total["cost_micros"] == 123 and data["series"][1]["duration_p95_ms"] is None
    assert len(data["rows"]) == 1 and len(data["recent"]) == 2
    csv_result = await report_client.get(URL + ".csv", params=query, headers=h)
    assert csv_result.status_code == 200 and "secret-" not in csv_result.text
    _, group, totals = csv.reader(io.StringIO(csv_result.text))
    assert group[:4] == ["'=rank", "a", "2", "1"] and group[10] == "0.000123"
    assert totals[2:] == group[2:] and totals[0] == "合计"
    empty = await report_client.get(URL, params=query | {"model": "' OR 1=1"}, headers=h)
    assert empty.json()["rows"] == [] and empty.json()["total"]["calls"] == 0
    audit = await report_client.get(
        "/api/v1/audit/events",
        params={"action": "observability.export"},
        headers=idp.headers("admin", ["platform_admin"]),
    )
    assert audit.json()["items"][0]["after"]["calls"] == 2
