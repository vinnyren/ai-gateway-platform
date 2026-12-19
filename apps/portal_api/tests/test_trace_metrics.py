from datetime import UTC, datetime, timedelta

import httpx
import pytest
from portal_fakes import FakeIdP

from gw_contracts.clickhouse import ClickHouse
from portal_api.channels import HealthPolicy, health


@pytest.mark.parametrize(
    ("samples", "expected"),
    [(0, "idle"), (1, "insufficient"), (9, "insufficient"), (10, "degraded")],
)
async def test_health_sample_boundary(ch: ClickHouse, samples: int, expected: str) -> None:
    now = datetime(2026, 12, 18, 11, 55, tzinfo=UTC)
    await ch.insert(
        "usage_event",
        [
            dict(
                call_id=str(i),
                channel_id="rank",
                succeeded=False,
                occurred_at=(now + timedelta(seconds=delta)).strftime("%Y-%m-%d %H:%M:%S"),
            )
            for i, delta in enumerate([1, -901, *[-900] * samples])
        ],
    )
    result = await health(ch, "rank", now)
    assert (result.status, result.calls, result.failed, result.min_calls) == (
        expected,
        samples,
        samples,
        10,
    )
    assert result.source == "metered"


async def test_retries_and_unmetered_failures(
    report_client: httpx.AsyncClient, idp: FakeIdP, ch: ClickHouse
) -> None:
    at = "2026-12-17 13:00:00"
    base = dict(
        principal_kind="department",
        principal_id="private-tenant",
        occurred_at=at,
        model="entry",
        duration_ms=42,
        call_id="private-call",
        upstream_version="v3",
    )
    records = []
    for n in range(10):
        item = base | dict(
            request_id=f"private-{n}",
            channel_id="backup" if n == 2 else "a",
            succeeded=n >= 2,
            sequence=2 if n == 2 else 1,
        )
        records.append(item | dict(kind="request", stage="complete"))
        if n == 2:
            records.append(
                item
                | dict(
                    kind="attempt",
                    attempt_id="first",
                    channel_id="a",
                    sequence=1,
                    succeeded=False,
                    error_code="429",
                )
            )
        records.append(
            item
            | dict(
                kind="attempt",
                attempt_id="last",
                error_code="timeout" if n < 2 else "",
                target_model="backup" if n == 2 else "entry",
            )
        )
    await ch.insert("request_trace", records)
    await ch.insert("request_trace", records)
    assert (
        await health(ch, "a", datetime(2026, 12, 17, 13, 1, tzinfo=UTC), policy=HealthPolicy())
    ).failed == 3
    url = "/api/v1/insights/traffic"
    params = {"start": "2026-12-17", "end": "2026-12-18"}
    h = idp.headers("ops", ["operations"])
    for path in (url, url + ".csv"):
        for auth in [idp.headers("d", ["dept_admin"]), idp.customer_headers("client")]:
            assert (await report_client.get(path, params=params, headers=auth)).status_code == 403
        response = await report_client.get(path, params=params, headers=h)
        assert response.status_code == 200, response.text
        assert "private-" not in response.text
    report = (await report_client.get(url, params=params, headers=h)).json()
    assert (report["requests"], report["request_ok"], report["attempts"], report["attempt_ok"]) == (
        10,
        8,
        11,
        8,
    )
    assert len(report["recent"]) == 10
    assert sum(len(r["steps"]) for r in report["recent"]) == 11
    for name, value, count in [
        ("channel_id", "backup", 1),
        ("model", "unknown", 0),
        ("scope", "customer_org", 0),
    ]:
        report = (await report_client.get(url, params=params | {name: value}, headers=h)).json()
        assert report["requests"] == count
