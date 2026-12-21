"""内容留存：部门开关审批、调阅审批与读取、加密销毁（方案 5.13）。"""

import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.content_archive import content_key, object_key, seal
from gw_contracts.events import ContentRecord, PrincipalKind
from portal_api import content
from portal_api.audit import Actor
from portal_api.content import ContentArchive, retention_cutoff, shred_expired
from portal_api.db import make_engine
from portal_api.models import AuditLog

ADMIN = "admin-sub"
DAY = date(2026, 12, 12)


def _compliance(idp: FakeIdP, sub: str = "comp-a") -> dict[str, str]:
    return idp.headers(sub, ["compliance"])


async def _department(client: httpx.AsyncClient, idp: FakeIdP) -> str:
    h = idp.headers(ADMIN, ["platform_admin"])
    dept = (await client.post("/api/v1/departments", json={"name": "研发部"}, headers=h)).json()
    await client.post(
        f"/api/v1/departments/{dept['id']}/employees",
        json={"idp_subject": "bob", "display_name": "bob"},
        headers=h,
    )
    bob = (await client.get(f"/api/v1/departments/{dept['id']}/employees", headers=h)).json()[0]
    await client.post(
        f"/api/v1/departments/{dept['id']}/role-bindings",
        json={"employee_id": bob["id"], "role": "dept_admin"},
        headers=h,
    )
    return str(dept["id"])


async def _archive_call(
    archive: ContentArchive, dept: str, call_id: str, day: date = DAY
) -> ContentRecord:
    """模拟 portal_worker 写入一条内容。"""
    record = ContentRecord(
        call_id=call_id,
        principal_kind=PrincipalKind.DEPARTMENT,
        principal_id=dept,
        token_id="tok-1",
        model="fake-chat",
        succeeded=True,
        occurred_at=datetime(day.year, day.month, day.day, 10, tzinfo=UTC),
        request=[{"role": "user", "content": f"机密 {call_id}"}],
        response={"choices": [{"message": {"content": "pong"}}]},
    )
    dek = await archive.keys.data_key(PrincipalKind.DEPARTMENT, dept, day, create=True)
    assert dek is not None
    key = object_key(PrincipalKind.DEPARTMENT, dept, day, call_id)
    await archive.objects.put(key, seal(dek, key, record))
    return record


# ---------- 留存开关 ----------


async def test_retention_switch_goes_through_approval_and_projects_to_team(
    client: httpx.AsyncClient, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    dept = await _department(client, idp)
    team = litellm.teams[f"dept-{dept}"]
    assert team["metadata"]["retain_content"] is True  # 默认留存

    r = await client.post(
        f"/api/v1/departments/{dept}/content-retention-requests",
        json={"retain": False, "reason": "纯内部测试数据"},
        headers=idp.headers("bob"),
    )
    assert r.status_code == 201, r.text
    approval = r.json()
    assert approval["current"] == {"retain_content": True}
    assert team["metadata"]["retain_content"] is True  # 待审期间不变

    # 财务与部门管理员都无权复核
    for headers in (idp.headers("fin", ["finance"]), idp.headers("bob")):
        r = await client.post(
            f"/api/v1/approvals/{approval['id']}/approve", json={}, headers=headers
        )
        assert r.status_code == 403
    r = await client.post(
        f"/api/v1/approvals/{approval['id']}/approve", json={}, headers=_compliance(idp)
    )
    assert r.status_code == 200 and r.json()["status"] == "applied", r.text
    assert team["metadata"] == {"department_id": dept, "retain_content": False}
    depts = (await client.get("/api/v1/departments", headers=idp.headers("bob"))).json()
    assert depts[0]["retain_content"] is False


async def test_members_cannot_request_retention_change(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    dept = await _department(client, idp)
    await client.post(
        f"/api/v1/departments/{dept}/employees",
        json={"idp_subject": "alice", "display_name": "alice"},
        headers=idp.headers(ADMIN, ["platform_admin"]),
    )
    r = await client.post(
        f"/api/v1/departments/{dept}/content-retention-requests",
        json={"retain": False, "reason": "x"},
        headers=idp.headers("alice"),
    )
    assert r.status_code == 403


# ---------- 调阅 ----------


async def _request_access(
    client: httpx.AsyncClient, idp: FakeIdP, dept: str, call_id: str, sub: str = "comp-a"
) -> httpx.Response:
    return await client.post(
        "/api/v1/content-access-requests",
        json={
            "department_id": dept,
            "day": DAY.isoformat(),
            "call_id": call_id,
            "purpose": "regulator",
            "reason": "监管调取 2026-001 号",
        },
        headers=_compliance(idp, sub),
    )


async def test_content_access_flow(
    content_client: httpx.AsyncClient,
    idp: FakeIdP,
    archive: ContentArchive,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    client = content_client
    dept = await _department(client, idp)
    record = await _archive_call(archive, dept, "call-1")

    # 部门管理员不能发起调阅
    r = await client.post(
        "/api/v1/content-access-requests",
        json={
            "department_id": dept,
            "day": DAY.isoformat(),
            "call_id": "call-1",
            "purpose": "owner_request",
            "reason": "x",
        },
        headers=idp.headers("bob"),
    )
    assert r.status_code == 403

    r = await _request_access(client, idp, dept, "call-1")
    assert r.status_code == 201, r.text
    approval = r.json()
    assert approval["target_id"] == f"{dept}/{DAY.isoformat()}/call-1"
    assert approval["department_id"] == dept

    # 批准前不能读
    r = await client.get(f"/api/v1/content-access/{approval['id']}", headers=_compliance(idp))
    assert r.status_code == 409
    r = await client.post(
        f"/api/v1/approvals/{approval['id']}/approve", json={}, headers=_compliance(idp, "comp-b")
    )
    assert r.status_code == 200 and r.json()["status"] == "applied", r.text

    # 只有发起人能读
    r = await client.get(
        f"/api/v1/content-access/{approval['id']}", headers=_compliance(idp, "comp-b")
    )
    assert r.status_code == 403
    r = await client.get(f"/api/v1/content-access/{approval['id']}", headers=_compliance(idp))
    assert r.status_code == 200, r.text
    assert r.json()["request"] == record.request

    async with sessionmaker() as session:
        reads = (
            await session.scalars(select(AuditLog).where(AuditLog.action == "content.read"))
        ).all()
    assert [(a.actor, a.resource_id) for a in reads] == [
        ("comp-a", f"{dept}/{DAY.isoformat()}/call-1")
    ]

    async with sessionmaker() as session:
        denied = list(
            await session.scalars(select(AuditLog).where(AuditLog.action == "content.denied"))
        )
        assert {row.actor for row in denied} >= {"bob", "comp-a", "comp-b"}
        assert all("机密" not in str(row.after) for row in denied)
    assert (
        await client.post(
            f"/api/v1/content-access/{approval['id']}/evidence", headers=_compliance(idp)
        )
    ).status_code == 403
    # 超过时限
    async with sessionmaker() as session:
        with pytest.raises(content.ContentAccessError) as exc:
            await content.read_granted(
                session,
                archive,
                Actor("comp-a", "staff"),
                uuid.UUID(approval["id"]),
                now=datetime.now(UTC) + content.ACCESS_WINDOW + timedelta(minutes=1),
            )
    assert exc.value.code == 410


async def test_access_request_for_day_without_content_is_rejected(
    content_client: httpx.AsyncClient, idp: FakeIdP, archive: ContentArchive
) -> None:
    client = content_client
    dept = await _department(client, idp)
    r = await _request_access(client, idp, dept, "call-x")
    assert r.status_code == 404


# ---------- 加密销毁 ----------


@pytest.mark.parametrize(
    ("today", "cutoff"),
    [
        (date(2026, 12, 12), date(2026, 6, 12)),
        (date(2026, 8, 31), date(2026, 2, 28)),
        (date(2027, 3, 31), date(2026, 9, 30)),
        (date(2026, 1, 15), date(2025, 7, 15)),
    ],
)
def test_retention_cutoff(today: date, cutoff: date) -> None:
    assert retention_cutoff(today) == cutoff


async def test_shred_destroys_expired_keys_then_purges_objects(
    content_client: httpx.AsyncClient,
    idp: FakeIdP,
    archive: ContentArchive,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    client = content_client
    dept = await _department(client, idp)
    old_day, kept_day = date(2026, 6, 11), date(2026, 6, 12)
    await _archive_call(archive, dept, "old-1", old_day)
    await _archive_call(archive, dept, "old-2", old_day)
    await _archive_call(archive, dept, "kept", kept_day)
    await _archive_call(archive, dept, "call-1")  # DAY，用于调阅

    r = await _request_access(client, idp, dept, "call-1")
    await client.post(
        f"/api/v1/approvals/{r.json()['id']}/approve", json={}, headers=_compliance(idp, "comp-b")
    )

    report = await shred_expired(sessionmaker, archive.objects, today=date(2026, 12, 12))
    assert (report.destroyed, report.purged_days, report.purged_objects) == (1, 1, 2)
    assert (
        await archive.keys.data_key(PrincipalKind.DEPARTMENT, dept, old_day, create=False) is None
    )
    # 已销毁的日期不会再生成新密钥（迟到内容被 worker 丢弃）
    assert await archive.keys.data_key(PrincipalKind.DEPARTMENT, dept, old_day, create=True) is None
    remaining = await archive.objects.keys(f"department/{dept}/")
    assert sorted(remaining) == sorted(
        [
            object_key(PrincipalKind.DEPARTMENT, dept, kept_day, "kept"),
            object_key(PrincipalKind.DEPARTMENT, dept, DAY, "call-1"),
        ]
    )

    again = await shred_expired(sessionmaker, archive.objects, today=date(2026, 12, 12))
    assert again == content.ShredReport(0, 0, 0)

    # 调阅当日内容到期销毁后，已批准的调阅也读不到了
    report = await shred_expired(sessionmaker, archive.objects, today=date(2027, 6, 13))
    assert report.destroyed == 2
    r = await client.get(f"/api/v1/content-access/{r.json()['id']}", headers=_compliance(idp))
    assert r.status_code == 410

    async with sessionmaker() as session:
        actions = (
            await session.scalars(
                select(AuditLog.action).where(AuditLog.resource_type == "content_key")
            )
        ).all()
    assert actions.count("content_key.destroy") == 3 and actions.count("content_key.purge") == 3
    verify = await client.get("/api/v1/audit/verify", headers=idp.headers("aud", ["auditor"]))
    assert verify.json()["ok"]


async def test_shred_drill_only_touches_given_department(
    archive: ContentArchive, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """演练：把日期设到未来、只销毁指定部门；其他部门同日内容不受影响，审计带演练标注。"""
    drill, other = str(uuid.uuid4()), str(uuid.uuid4())
    await _archive_call(archive, drill, "d-1")
    await _archive_call(archive, other, "o-1")
    report = await shred_expired(
        sessionmaker,
        archive.objects,
        today=date(2027, 12, 31),
        principal_id=drill,
        note="drill: as of 2027-12-31",
    )
    assert (report.destroyed, report.purged_objects) == (1, 1)
    assert await archive.keys.data_key(PrincipalKind.DEPARTMENT, drill, DAY, create=False) is None
    assert await archive.keys.data_key(PrincipalKind.DEPARTMENT, other, DAY, create=False)
    assert await archive.objects.keys(f"department/{other}/")
    async with sessionmaker() as session:
        notes = (
            await session.scalars(
                select(AuditLog.note).where(AuditLog.resource_type == "content_key")
            )
        ).all()
    assert notes == ["drill: as of 2027-12-31"] * 2


async def test_content_key_table_matches_shared_definition(database_url: str) -> None:
    """content_key 的 DDL 在 Alembic 迁移里，Table 定义在 gw_contracts，两者必须一致。"""
    engine = make_engine(database_url)
    async with engine.connect() as conn:
        columns, pk = await conn.run_sync(
            lambda sync: (
                inspect(sync).get_columns("content_key"),
                inspect(sync).get_pk_constraint("content_key"),
            )
        )
    await engine.dispose()
    migrated = {c["name"]: (type(c["type"]).__name__, c["nullable"]) for c in columns}
    shared = {c.name: (None, c.nullable) for c in content_key.columns}
    assert migrated.keys() == shared.keys()
    assert {k: v[1] for k, v in migrated.items()} == {k: v[1] for k, v in shared.items()}
    assert pk["constrained_columns"] == [c.name for c in content_key.primary_key.columns]


async def test_shred_revisits_recently_destroyed_days(
    content_client: httpx.AsyncClient,
    idp: FakeIdP,
    archive: ContentArchive,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """worker 缓存的 DEK 在销毁后仍可能写入迟到的对象；下次运行要把它清掉。"""
    dept = await _department(content_client, idp)
    old_day = date(2026, 6, 11)
    await _archive_call(archive, dept, "old-1", old_day)
    first = await shred_expired(sessionmaker, archive.objects, today=date(2026, 12, 12))
    assert (first.destroyed, first.purged_objects) == (1, 1)

    stale = object_key(PrincipalKind.DEPARTMENT, dept, old_day, "late-1")
    await archive.objects.put(stale, b"GWC1 written with a cached key")
    second = await shred_expired(sessionmaker, archive.objects, today=date(2026, 12, 12))
    assert (second.destroyed, second.purged_objects, second.purged_days) == (0, 1, 1)
    assert await archive.objects.keys(f"department/{dept}/") == []

    async with sessionmaker() as session:
        purges = (
            await session.scalars(
                select(AuditLog.after).where(AuditLog.action == "content_key.purge")
            )
        ).all()
    assert purges == [{"objects_deleted": 1}, {"objects_deleted": 1}]


async def test_hold_preserves_key_and_object_until_other_actor_releases(
    content_client: httpx.AsyncClient,
    idp: FakeIdP,
    archive: ContentArchive,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = content_client
    dept = await _department(client, idp)
    creator = idp.headers(ADMIN, ["platform_admin"])
    checker = idp.headers("finance", ["finance"])
    path = "/api/v1/governance/retention"
    await _archive_call(archive, dept, "protected", DAY)
    await _archive_call(archive, dept, "unprotected", DAY - timedelta(days=1))
    ref = content.ContentRef(uuid.UUID(dept), DAY, "protected")
    data = {
        "kind": "department",
        "principal_id": dept,
        "since": str(DAY),
        "until": str(DAY),
        "revision": (await client.get(path, headers=creator)).json()["revision"],
        "note": "test",
    }
    assert (await client.post(path + "/holds", headers=creator, json=data)).status_code == 204
    status = (await client.get(path, headers=creator)).json()
    release = path + "/holds/" + str(status["holds"][0]["id"]) + "/release"
    decision = {"revision": status["revision"], "note": "verified"}
    assert (await client.post(release, headers=creator, json=decision)).status_code == 403
    future = date(2028, 1, 1)
    report = await shred_expired(sessionmaker, archive.objects, today=future)
    assert report.held_days == 1 and report.destroyed == 1
    assert await archive.objects.get(ref.object_key) is not None
    assert await archive.keys.data_key(PrincipalKind.DEPARTMENT, dept, DAY, create=False)
    assert (await client.post(release, headers=checker, json=decision)).status_code == 204
    assert (await client.post(release, headers=checker, json=decision)).status_code == 409

    async def unavailable(prefix: str) -> int:
        raise OSError("unavailable")

    with monkeypatch.context() as m:
        m.setattr(archive.objects, "delete_prefix", unavailable)
        failed = await shred_expired(sessionmaker, archive.objects, today=future)
    assert failed.purge_failures and failed.destroyed == 1
    assert await archive.objects.get(ref.object_key) is not None
    retry = await shred_expired(sessionmaker, archive.objects, today=future)
    assert not retry.purge_failures and retry.purged_objects == 1
    assert await archive.objects.get(ref.object_key) is None
    async with sessionmaker() as session:
        actions = set(await session.scalars(select(AuditLog.action)))
        assert {
            "governance.hold_create",
            "governance.hold_release",
            "governance.denied",
            "content_key.purge_failed",
        } <= actions


async def test_export_requires_scoped_grant_and_valid_window(
    content_client: httpx.AsyncClient,
    idp: FakeIdP,
    archive: ContentArchive,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    import base64
    import hashlib
    import io
    import json

    import pyzipper

    from portal_api.models import Approval

    client = content_client
    dept = await _department(client, idp)
    record = await _archive_call(archive, dept, "case-12")
    resp = await client.post(
        "/api/v1/content-access-requests",
        json={
            "department_id": dept,
            "day": DAY.isoformat(),
            "call_id": "case-12",
            "purpose": "regulator",
            "allow_export": True,
            "reason": "监管调阅与取证",
        },
        headers=_compliance(idp),
    )
    uid = resp.json()["id"]
    url = f"/api/v1/content-access/{uid}/evidence"
    assert (await client.post(url, headers=_compliance(idp))).status_code == 409
    peer = _compliance(idp, "comp-b")
    assert (await client.post(f"/api/v1/approvals/{uid}/approve", json={}, headers=peer)).is_success
    assert (await client.post(url, headers=peer)).status_code == 403
    resp = await client.post(url, headers=_compliance(idp))
    assert resp.status_code == 200 and "no-store" in resp.headers["cache-control"]
    data = resp.json()
    blob = base64.b64decode(data["archive"])
    assert hashlib.sha256(blob).hexdigest() == data["sha256"]
    with pyzipper.AESZipFile(io.BytesIO(blob)) as package:
        with pytest.raises(RuntimeError):
            package.read("record.json")
        package.setpassword(data["password"].encode())
        saved = package.read("record.json")
        meta = json.loads(package.read("manifest.json"))
        assert meta["files"]["record.json"] == hashlib.sha256(saved).hexdigest()
        assert ContentRecord.model_validate_json(saved) == record
        assert meta["target"].startswith(dept + "/")
    async with sessionmaker.begin() as session:
        audit_row = await session.scalar(
            select(AuditLog).where(AuditLog.action == "content.export")
        )
        assert audit_row and audit_row.after and audit_row.after["sha256"] == data["sha256"]
        item = await session.get(Approval, uuid.UUID(uid))
        assert item
        item.decided_at = datetime.now(UTC) - content.ACCESS_WINDOW - timedelta(minutes=1)
    assert (await client.post(url, headers=_compliance(idp))).status_code == 410
