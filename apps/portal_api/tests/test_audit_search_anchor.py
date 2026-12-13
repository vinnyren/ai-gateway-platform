"""审计检索 API 与每日链尾锚定（方案 5.11）。"""

from datetime import UTC, date, datetime, timedelta

import httpx
from portal_fakes import FakeIdP
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import audit
from portal_api.audit import Actor
from portal_api.audit_anchor import Anchor, AnchorStore, anchor_key, anchor_tail
from portal_api.models import AuditLog

ALICE = Actor(subject="alice", realm="staff")
BOB = Actor(subject="bob", realm="staff")
URL = "/api/v1/audit/events"


async def _append(
    sessionmaker: async_sessionmaker[AsyncSession], actor: Actor, action: str, rid: str
) -> None:
    async with sessionmaker() as s, s.begin():
        await audit.append(s, actor, action, "api_token", rid, after={"n": rid})


async def test_search_filters_and_pages(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    for i in range(5):
        await _append(sessionmaker, ALICE, "token.issue", f"t{i}")
    await _append(sessionmaker, BOB, "token.revoke", "t1")
    await _append(sessionmaker, BOB, "token_x.other", "t9")  # 「token.」前缀不应匹配下划线
    h = idp.headers("aud", ["auditor"])

    page = (await client.get(URL, params={"limit": 3}, headers=h)).json()
    ids = [e["id"] for e in page["items"]]
    assert len(ids) == 3 and ids == sorted(ids, reverse=True)
    rest = (
        await client.get(URL, params={"limit": 10, "before_id": page["next_before_id"]}, headers=h)
    ).json()
    assert rest["next_before_id"] is None
    assert len(page["items"]) + len(rest["items"]) == 7

    by_actor = (await client.get(URL, params={"actor": "bob"}, headers=h)).json()["items"]
    assert {e["action"] for e in by_actor} == {"token.revoke", "token_x.other"}
    prefix = (await client.get(URL, params={"action": "token."}, headers=h)).json()["items"]
    assert {e["action"] for e in prefix} == {"token.issue", "token.revoke"}
    exact = (
        await client.get(URL, params={"resource_type": "api_token", "resource_id": "t1"}, headers=h)
    ).json()["items"]
    assert [e["action"] for e in exact] == ["token.revoke", "token.issue"]
    assert exact[1]["after"] == {"n": "t1"} and len(exact[1]["hash"]) == 64

    now = datetime.now(UTC)
    window = (
        await client.get(
            URL,
            params={"start": (now - timedelta(minutes=5)).isoformat(), "end": now.isoformat()},
            headers=h,
        )
    ).json()["items"]
    assert len(window) == 7
    future = (
        await client.get(URL, params={"start": (now + timedelta(hours=1)).isoformat()}, headers=h)
    ).json()["items"]
    assert future == []
    naive = await client.get(URL, params={"start": "2026-12-13T00:00:00"}, headers=h)
    assert naive.status_code == 422


async def test_search_requires_audit_read(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    assert (await client.get(URL, headers=idp.headers("someone"))).status_code == 403
    assert (await client.get(URL, headers=idp.headers("fin", ["finance"]))).status_code == 403
    r = await client.get(URL, headers=idp.headers("adm", ["platform_admin"]))
    assert r.status_code == 200


async def test_anchor_daily_and_incremental(
    sessionmaker: async_sessionmaker[AsyncSession], anchors: AnchorStore
) -> None:
    day1, day2 = date(2026, 12, 13), date(2026, 12, 14)
    # 链为空时也能锚定（锚定创世哈希）
    async with sessionmaker() as s:
        empty = await anchor_tail(s, anchors, date(2026, 12, 12))
    assert empty.written is not None and empty.written.tail_id == 0

    for i in range(3):
        await _append(sessionmaker, ALICE, "token.issue", f"t{i}")
    async with sessionmaker() as s:
        first = await anchor_tail(s, anchors, day1)
    assert first.written is not None and first.written.checked == 3
    assert first.written.key == anchor_key(day1)
    assert first.written.previous == anchor_key(date(2026, 12, 12))

    # 同一天再跑：只校验，不覆盖
    async with sessionmaker() as s:
        again = await anchor_tail(s, anchors, day1)
    assert again.written is None and again.chain.ok and again.anchors.ok

    await _append(sessionmaker, BOB, "token.revoke", "t1")
    async with sessionmaker() as s:
        second = await anchor_tail(s, anchors, day2)
        last = await s.scalar(select(AuditLog).order_by(AuditLog.id.desc()).limit(1))
    assert second.written is not None
    # 只复算上一个锚点之后的新行
    assert second.written.checked == 1
    assert last is not None and second.written.tail_hash == last.hash
    assert second.written.tail_id == last.id
    assert second.anchors.checked == 2

    # 锚点在对象锁定期内：删不掉
    versions = await anchors.versions()
    vid = versions[anchor_key(day1)][0]
    try:
        anchors.client.delete_object(
            Bucket=anchors.bucket, Key=anchors.root + anchor_key(day1), VersionId=vid
        )
        raise AssertionError("locked anchor was deleted")
    except anchors.client.exceptions.ClientError as exc:
        assert "AccessDenied" in str(exc)


async def test_rewritten_chain_is_caught_by_anchor(
    client: httpx.AsyncClient,
    anchor_client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    anchors: AnchorStore,
) -> None:
    """拥有超级权限的攻击者改了一行并重算整条链：库内自校验通过，但对不上锚点。"""
    for i in range(3):
        await _append(sessionmaker, ALICE, "token.issue", f"t{i}")
    async with sessionmaker() as s:
        assert (await anchor_tail(s, anchors, date(2026, 12, 13))).written is not None

    async with sessionmaker() as s, s.begin():
        await s.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_no_update_delete"))
        rows = (await s.scalars(select(AuditLog).order_by(AuditLog.id))).all()
        prev = audit.GENESIS_HASH
        for row in rows:
            if row.id == rows[1].id:
                row.actor = "mallory"
            row.prev_hash = prev
            row.hash = audit.compute_hash(prev, row)
            prev = row.hash
        await s.flush()
        await s.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_no_update_delete"))

    h = idp.headers("aud", ["auditor"])
    plain = (await client.get("/api/v1/audit/verify", headers=h)).json()
    assert plain["ok"] is True and plain["anchors"] is None  # 不接锚点时发现不了
    report = (await anchor_client.get("/api/v1/audit/verify", headers=h)).json()
    assert report["ok"] is False
    assert report["anchors"]["ok"] is False and "hash mismatch" in report["anchors"]["problems"][0]

    async with sessionmaker() as s:
        result = await anchor_tail(s, anchors, date(2026, 12, 14))
    assert result.written is None and not result.anchors.ok


async def test_overwritten_anchor_is_detected(
    anchor_client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    anchors: AnchorStore,
) -> None:
    await _append(sessionmaker, ALICE, "token.issue", "t0")
    async with sessionmaker() as s:
        written = (await anchor_tail(s, anchors, date(2026, 12, 13))).written
    assert written is not None
    report = (
        await anchor_client.get("/api/v1/audit/verify", headers=idp.headers("a", ["auditor"]))
    ).json()
    assert report["ok"] is True and report["anchors"]["checked"] == 1
    assert report["anchors"]["latest_tail_id"] == written.tail_id

    # 覆盖同名锚点只会多出一个版本，校验据此判为篡改
    forged = Anchor(written.key, written.tail_id, "f" * 64, written.anchored_at, 1, None)
    await anchors.put(forged)
    report = (
        await anchor_client.get("/api/v1/audit/verify", headers=idp.headers("a", ["auditor"]))
    ).json()
    assert report["ok"] is False and "2 versions" in report["anchors"]["problems"][0]
