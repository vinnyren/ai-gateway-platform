"""使用独立的 PostgreSQL、ClickHouse 和 S3 前缀核验保全与恢复。"""

import gzip
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.content_archive import ObjectStore
from portal_api import audit, governance, retention_evidence, run_center
from portal_api.models import AuditLog

PATH = "/api/v1/governance/retention"
Sessions = async_sessionmaker[AsyncSession]


async def test_inspect_review_history_failure_and_export(
    report_client: httpx.AsyncClient, sessionmaker: Sessions, idp: FakeIdP
) -> None:
    signer = idp.headers("signer", ["compliance", "platform_admin"])
    admin = idp.headers("checker", ["platform_admin"])
    reader = idp.headers("reader", ["auditor"])

    async def read() -> dict[str, Any]:
        result = await report_client.get(PATH, headers=reader)
        assert result.status_code == 200
        return dict(result.json())

    sign = {
        "value": (await read())["policy"]["content_months"],
        "reference": "test",
        "note": "已签",
    }
    response = await report_client.put(
        "/api/v1/compliance/checklist/content_retention_period", headers=signer, json=sign
    )
    assert response.status_code == 200
    body = {"revision": (await read())["revision"], "note": "复核配置"}
    assert (await report_client.post(PATH + "/review", headers=admin, json=body)).status_code == 204
    reviewed = await read()
    key = reviewed["latest"]["id"]
    assert reviewed["reviewed"] and not reviewed["healthy"]
    async with sessionmaker.begin() as session:
        for name, task in run_center.TASKS.items():
            if task.group == "审计与留存":
                await session.execute(
                    text("""
                   INSERT INTO maintenance_run(task,started_at,finished_at,exit_code)
                   VALUES (:name, now(), now(), :code)
                """),
                    {"name": name, "code": int(name == "shred-content")},
                )
    failed = await read()
    assert failed["execution_state"] == "failed" and failed["history"][0]["id"] == key
    body = {"revision": failed["revision"], "note": "恢复抽检"}
    assert (
        await report_client.post(PATH + "/inspect", headers=reader, json=body)
    ).status_code == 403
    assert (
        await report_client.post(PATH + "/inspect", headers=admin, json=body)
    ).status_code == 204
    inspected = await read()
    assert inspected["evidence_state"] == "unknown" and not inspected["healthy"]
    assert inspected["inspection"]["checks"][0]["label"] == "存储时区"
    export = PATH + "/evidence.json"
    params = {"revision": inspected["revision"]}
    denied = await report_client.get(export, headers=idp.headers("employee"), params=params)
    assert denied.status_code == 403
    evidence = await report_client.get(export, headers=reader, params=params)
    assert evidence.status_code == 200 and "s3_secret" not in evidence.text
    async with sessionmaker.begin() as session:
        event = await session.scalar(
            select(AuditLog).where(AuditLog.action == "governance.retention_export")
        )
        assert (
            event
            and event.after
            and event.after["file_sha256"] == hashlib.sha256(evidence.content).hexdigest()
        )
        denials = list(
            await session.scalars(select(AuditLog).where(AuditLog.action == "governance.denied"))
        )
        assert {e.actor for e in denials} == {"employee", "reader"}
        await session.execute(
            text("UPDATE maintenance_run SET exit_code=0 WHERE task='shred-content'")
        )
        expires = datetime.now(UTC) - timedelta(days=1)
        snapshot = inspected["inspection"] | {
            "checked_at": expires - timedelta(days=1),
            "valid_until": expires,
        }
        await audit.append(
            session,
            audit.Actor("auditor", "staff"),
            "governance.retention_inspect",
            governance.RETENTION,
            "inspection",
            after=snapshot,
        )
    expired = await read()
    assert expired["execution_state"] == "ok" and expired["evidence_state"] == "expired"
    assert expired["reviewed"] and expired["history"][0]["id"] == key and not expired["healthy"]


async def test_manifest_recovery_and_missing_or_corrupt_object(
    objects: ObjectStore, ch: ClickHouse, sessionmaker: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    from portal_api.settings import Settings

    prefix = "usage-event/202502/20260301T000000Z-" + "a" * 32 + "/"
    raw = b'{"call_id":"private","principal_id":"A","occurred_at":"2025-02-01 01:01:01.000"}\n'
    days = []
    for i in range(1, 29):
        day = f"2025-02-{i:02d}"
        key = prefix + day + ".jsonl.gz"
        data = raw if i == 1 else b""
        days.append(
            {
                "day": day,
                "key": key,
                "rows": int(i == 1),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
        await objects.put(key, gzip.compress(data))
    manifest = {"table": "usage_event", "month": 202502, "rows": 1, "days": days}
    await objects.put(prefix + "manifest.json", json.dumps(manifest).encode())
    batch = {
        "prefix": prefix,
        "month": 202502,
        "rows": 1,
        "days": 28,
        "archived_at": "2026-03-01 00:00:00.000",
    }
    await ch.insert("usage_archive", [batch])
    await ch.insert(
        "usage_daily",
        [
            {
                "day": "2025-02-01",
                "principal_kind": "department",
                "principal_id": "A",
                "model": "test",
                "channel_id": "c",
                "calls": 1,
                "computed_at": "2025-02-03 00:00:00.000",
            }
        ],
    )
    monkeypatch.setattr(ObjectStore, "create", lambda *args: objects)
    settings = Settings(
        s3_access_key="test",
        s3_secret_key=SecretStr("test"),
        s3_bucket=objects.bucket,
        usage_archive_bucket=objects.bucket,
    )
    async with sessionmaker() as session:
        inspection = await retention_evidence.collect(session, settings, ch, "synthetic")
    assert inspection.checks[-1].state == "ok" and "private" not in inspection.model_dump_json()
    assert "usage_daily" in inspection.checks[1].detail
    assert {c.label for c in inspection.checks} >= {"用量桶生命周期", "内容桶生命周期"}
    await objects.put(
        prefix + "2025-02-01.jsonl.gz", gzip.compress(raw.replace(b"private", b"different"))
    )
    assert (await retention_evidence.verify_archive(objects, batch))[-1].state == "failed"
    await objects.put(prefix + "2025-02-01.jsonl.gz", gzip.compress(raw))
    await objects.delete([prefix + "2025-02-05.jsonl.gz"])
    assert (await retention_evidence.verify_archive(objects, batch))[0].state == "failed"
    await objects.put(prefix + "2025-02-05.jsonl.gz", gzip.compress(b""))
    assert all(
        item.state == "ok" for item in await retention_evidence.verify_archive(objects, batch)
    )
    await objects.put(prefix + "manifest.json", json.dumps(manifest | {"rows": 2}).encode())
    assert (await retention_evidence.verify_archive(objects, batch))[0].state == "failed"


async def test_scoped_trace_and_audit_capture_is_private_and_immutable(
    report_client: httpx.AsyncClient, sessionmaker: Sessions, idp: FakeIdP, ch: ClickHouse
) -> None:
    client = report_client
    creator = idp.headers("creator", ["platform_admin"])
    other = idp.headers("other", ["finance"])
    auditor = idp.headers("auditor", ["auditor"])
    dept = (await client.post("/api/v1/departments", headers=creator, json={"name": "A"})).json()[
        "id"
    ]
    now = datetime.now(UTC)
    day = now.date().isoformat()
    traces = []
    mirror = []
    for n, (subject, at) in enumerate(
        [(dept, now), ("other", now), (dept, now - timedelta(days=1))], 1
    ):
        stamp = at.strftime("%Y-%m-%d %H:%M:%S.000")
        traces.append(
            {
                "request_id": f"private-{n}",
                "kind": "entry",
                "principal_kind": "department",
                "principal_id": subject,
                "occurred_at": stamp,
            }
        )
        mirror.append(
            {
                "id": n,
                "resource_type": "department",
                "resource_id": subject,
                "occurred_at": stamp,
                "actor": "private-actor",
                "note": "confidential",
            }
        )
    await ch.insert("request_trace", traces)
    await ch.insert("audit_log", mirror)

    async def status() -> dict[str, Any]:
        return dict((await client.get(PATH, headers=auditor)).json())

    data = {
        "kind": "department",
        "principal_id": dept,
        "since": day,
        "until": day,
        "revision": (await status())["revision"],
        "note": "测试保全",
    }
    assert (await client.post(PATH + "/holds", headers=creator, json=data)).status_code == 204
    held = await status()
    path = f"{PATH}/holds/{held['holds'][0]['id']}"
    request = {"revision": held["revision"], "note": "固化"}
    assert (await client.post(path + "/capture", headers=auditor, json=request)).status_code == 403
    result = await client.post(path + "/capture", headers=creator, json=request)
    assert result.status_code == 204, result.text
    snapshot = await status()
    captures = snapshot["holds"][0]["captures"]
    assert {s["source"]: s["row_count"] for s in captures} == {"request_trace": 1, "audit_log": 1}
    assert "private-" not in json.dumps(snapshot)
    assert (await client.post(path + "/capture", headers=creator, json=request)).status_code == 409
    release = request | {"revision": snapshot["revision"]}
    assert (await client.post(path + "/release", headers=other, json=release)).status_code == 204
    released = await status()
    assert not released["holds"]
    assert (
        await client.post(
            path + "/capture", headers=other, json=request | {"revision": released["revision"]}
        )
    ).status_code == 409
    async with sessionmaker() as session:
        rows = (await session.execute(text("SELECT payload,sha256 FROM retention_capture"))).all()
        assert len(rows) == 2
        for row in rows:
            raw = gzip.decompress(row.payload)
            assert hashlib.sha256(raw).hexdigest() == row.sha256
            assert b"private-" in raw and b"confidential" not in raw
