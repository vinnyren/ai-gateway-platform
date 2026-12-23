"""TC-CUS-02 实际 PostgreSQL 与 Valkey 的预算、迟到结算、周期切换。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import redis.asyncio as redis
from customer_receiver import receive_budget
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from worker_billing import T0, _event, _org, _publish_book, _token

from gw_contracts.billing_state import HoldRequest, ReserveResult
from gw_contracts.customer_management import (
    AUTH_PREFIX,
    ISOLATION,
    PENDING,
    PortalBudgetEvent,
    PortalIdentity,
)
from gw_domain.plans import spend_fields
from portal_worker import billing_sync
from portal_worker.billing_sync import BillingSync
from portal_worker.customer_management import project_customers
from portal_worker.settlement import Settler


async def test_multi_key_member_budget_remains_correct_after_resync(
    portal_db: AsyncEngine, valkey: "redis.Redis", tmp_path: Path
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=100_000)
    token = await _token(portal_db, org)
    another = str(uuid4())
    now = datetime.now(UTC).replace(hour=3, minute=10, second=0, microsecond=0)
    if now > datetime.now(UTC):
        now -= timedelta(days=1)
    sync = BillingSync(portal_db, valkey, None)
    async with portal_db.begin() as conn:
        await conn.execute(
            text("UPDATE customer_org SET attribution_alias='acme', require_attribution=true")
        )
        member = str(await conn.scalar(text("SELECT member_id FROM api_token")))
        await conn.execute(
            text("""INSERT INTO api_token
            (id, customer_org_id, member_id, alias, models, status, litellm_key_hash)
            SELECT :id, customer_org_id, member_id, 'b', '{}', 'ACTIVE', :h FROM api_token"""),
            {"id": UUID(another), "h": f"hash-{another}"},
        )

    async def budget(target: str, version: int, cap: int, at: datetime) -> None:
        async with portal_db.begin() as conn:
            await conn.execute(
                text("""INSERT INTO customer_budget_version
              (customer_org_id,subject_id,version,period,cap_micros,webhook,reset_at,effective_at,operation_id)
              VALUES (:o,:s,:v,'daily',:cap,true,:at,:at,:op)"""),
                {
                    "o": UUID(org),
                    "s": UUID(target),
                    "v": version,
                    "cap": cap,
                    "at": at,
                    "op": uuid4(),
                },
            )

    await budget(member, 1, 2_000, now - timedelta(seconds=2))
    await budget(org, 1, 5_000, now - timedelta(seconds=2))
    await sync.resync_all(now)
    identity = PortalIdentity.model_validate_json(
        await valkey.get(AUTH_PREFIX + f"hash-{token}") or b""
    )
    assert identity.alias == "acme" and identity.member == member
    request = HoldRequest(
        uuid4().hex, org, "call", token, 1, "standard", 2_000, 600, member_id=member
    )

    def ms(n: int) -> int:
        return int(now.timestamp() * 1000) + n * 1000

    assert await sync.state.reserve(request, ms(0)) == ReserveResult.UNATTRIBUTED
    assert org.encode() in (await valkey.lindex(ISOLATION, 0) or b"")
    request = replace(request, attributed=True)
    assert await sync.state.reserve(request, ms(0)) == ReserveResult.OK
    second = replace(request, token_id=another, hold_id=uuid4().hex)
    assert await sync.state.reserve(second, ms(0)) == ReserveResult.CUSTOMER_BUDGET
    await sync.resync_all(now)
    assert await sync.state.reserve(second, ms(0)) == ReserveResult.CUSTOMER_BUDGET
    events = [
        v for v in await valkey.zrange(PENDING, 0, -1) if isinstance(v, bytes) and org.encode() in v
    ]
    assert len(events) == 1 and PortalBudgetEvent.model_validate_json(events[0]).entity_id == member
    await receive_budget(valkey, events[0], tmp_path)
    await budget(member, 2, 4_000, now + timedelta(seconds=1))
    await sync.resync_all(now + timedelta(seconds=2))
    assert await sync.state.reserve(second, ms(2)) == ReserveResult.OK
    current = await sync.state.hold(request.hold_id)
    assert current and current.created_ms == ms(0)
    settler = Settler(portal_db, valkey)
    event = _event(org, request.hold_id, token_id=token, occurred_at=now + timedelta(seconds=3))
    assert await settler.settle(event) == await settler.settle(event)
    await sync.resync_all(now + timedelta(seconds=3))
    third = replace(request, hold_id=uuid4().hex)
    assert await sync.state.reserve(third, ms(3)) == ReserveResult.CUSTOMER_BUDGET  # 组织
    assert await sync.state.reserve(replace(third, amount_micros=1_000), ms(3)) == ReserveResult.OK
    await sync.state.release(org, third.hold_id)
    await sync.state.release(org, second.hold_id)
    assert (
        await sync.state.reserve(replace(third, amount_micros=4_000), ms(86400)) == ReserveResult.OK
    )
    await sync.state.release(org, third.hold_id)
    for v in await valkey.zrange(PENDING, 0, -1):
        if isinstance(v, bytes) and org.encode() in v:
            await valkey.zrem(PENDING, v)


async def test_tag_cap_tracks_original_tags_during_hold_resync_and_settlement(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=100_000)
    token = await _token(portal_db, org)
    now = datetime.now(UTC).replace(hour=3, minute=30, second=0, microsecond=0) - timedelta(days=1)
    async with portal_db.begin() as conn:
        member = str(await conn.scalar(text("SELECT member_id FROM api_token")))
        await conn.execute(
            text("""INSERT INTO customer_budget_version
          (customer_org_id,subject_id,version,period,cap_micros,webhook,effective_at,operation_id,tag)
          VALUES (:org,:id,1,'daily',2500,true,:at,:op,'service')"""),
            {"org": UUID(org), "id": uuid4(), "at": now, "op": uuid4()},
        )
    sync = BillingSync(portal_db, valkey, None)
    await sync.resync_all(now)
    ms = int(now.timestamp() * 1000)
    request = HoldRequest(
        uuid4().hex,
        org,
        "test",
        token,
        1,
        "standard",
        2200,
        600,
        member_id=member,
        billing_tags=("service", "service", "team"),
    )
    assert await sync.state.reserve(request, ms) == ReserveResult.OK
    other = replace(request, hold_id=uuid4().hex, amount_micros=501)
    assert await sync.state.reserve(other, ms) == ReserveResult.CUSTOMER_BUDGET
    await sync.resync_all(now)
    assert await sync.state.reserve(other, ms) == ReserveResult.CUSTOMER_BUDGET
    event = _event(org, request.hold_id, token_id=token, occurred_at=now)
    result = await Settler(portal_db, valkey).settle(event)
    assert result and result.bill_micros == 2000
    async with portal_db.begin() as conn:
        row = (await conn.execute(text("SELECT billing_tags,point_quote FROM usage_record"))).one()
        assert row.billing_tags == ["service", "team"]
        assert row.point_quote["charged"] == "0.20"
    await sync.resync_all(now)
    assert await sync.state.reserve(other, ms) == ReserveResult.CUSTOMER_BUDGET
    assert await sync.state.reserve(replace(other, amount_micros=500), ms) == ReserveResult.OK
    allowed = replace(other, hold_id=uuid4().hex, billing_tags=("team",))
    assert await sync.state.reserve(allowed, ms) == ReserveResult.OK
    notices = [
        PortalBudgetEvent.model_validate_json(e)
        for e in await valkey.zrange(PENDING, 0, -1)
        if isinstance(e, (str, bytes))
    ]
    assert [e.scope for e in notices if e.org == org] == ["customer_tag"]


async def test_scoped_feeds_ignore_wrong_org_old_and_replayed_requests(
    portal_db: AsyncEngine,
) -> None:
    from gw_contracts.events import PrincipalKind
    from gw_contracts.request_trace import RequestTrace
    from portal_worker.trace_sink import distribute

    org = await _org(portal_db, paid=1)
    token = await _token(portal_db, org)
    team = uuid4()
    async with portal_db.begin() as conn:
        await conn.execute(
            text("""INSERT INTO customer_team
        (id,customer_org_id,code,name,quality_feed,incident_feed)
        VALUES (:team,:org,'q','quality',true,true)"""),
            {"team": team, "org": UUID(org)},
        )
        await conn.execute(
            text("UPDATE member SET customer_team_id=:t WHERE customer_org_id=:o"),
            {"t": team, "o": UUID(org)},
        )
        now = await conn.scalar(text("select clock_timestamp()"))
    event = RequestTrace(
        kind="request",
        request_id="one",
        sequence=1,
        call_id="private",
        principal_kind=PrincipalKind.CUSTOMER_ORG,
        principal_id=org,
        token_id=token,
        model="chat",
        stream=False,
        stage="upstream",
        succeeded=False,
        error_code="outage",
        occurred_at=now,
    )
    await distribute(
        portal_db,
        [
            event,
            event,
            event.model_copy(update={"principal_id": str(uuid4()), "request_id": "new"}),
            event.model_copy(update={"occurred_at": now - timedelta(days=1), "request_id": "old"}),
        ],
    )
    async with portal_db.begin() as conn:
        records = (await conn.execute(text("select * from team_trace_feed"))).all()
        assert len(records) == 2 and {r.stream for r in records} == {"quality", "incident"}
        assert "private" not in str(records)
        await conn.execute(text("UPDATE customer_team SET incident_feed=false,quality_feed=false"))
    await distribute(portal_db, [event.model_copy(update={"request_id": "later"})])
    async with portal_db.begin() as conn:
        assert await conn.scalar(text("select count(*) from team_trace_feed")) == 2


async def test_team_snapshot_prevents_cross_team_rebilling(
    portal_db: AsyncEngine, valkey: "redis.Redis", monkeypatch: pytest.MonkeyPatch
) -> None:
    """无别名的客户也按成员归属计量。转组不搬迁在途预扣、已结算用量或个人预算。"""
    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=100_000)
    first, second = await _token(portal_db, org), await _token(portal_db, org)
    a, b = uuid4(), uuid4()
    now = datetime.now(UTC).replace(hour=3, minute=0, second=0, microsecond=0) - timedelta(days=1)
    ms = int(now.timestamp() * 1000)
    async with portal_db.begin() as conn:
        for group, label in [(a, "a"), (b, "b")]:
            await conn.execute(
                text("""INSERT INTO customer_team (id,customer_org_id,name,code)
                VALUES (:id,:o,:code,:code)"""),
                {"id": group, "o": UUID(org), "code": label},
            )
        await conn.execute(text("UPDATE member SET customer_team_id=:t"), {"t": a})
        ids = {
            str(r.id): str(r.member_id)
            for r in await conn.execute(text("SELECT id,member_id FROM api_token"))
        }
        for subject, cap in [(UUID(org), 6000), (a, 3000), (b, 3500), (UUID(ids[first]), 5000)]:
            await conn.execute(
                text("""INSERT INTO customer_budget_version
              (customer_org_id,subject_id,is_team,version,period,cap_micros,webhook,effective_at,operation_id)
              VALUES (:org,:id,:team,1,'daily',:cap,:notify,:at,:op)"""),
                dict(
                    org=UUID(org),
                    id=subject,
                    team=subject in (a, b),
                    cap=cap,
                    notify=subject == a,
                    at=now,
                    op=uuid4(),
                ),
            )
    sync = BillingSync(portal_db, valkey, None)
    await sync.resync_all(now)
    state = sync.state

    def request(token: str, amount: int) -> HoldRequest:
        return HoldRequest(
            uuid4().hex, org, "call", token, 1, "standard", amount, 600, member_id=ids[token]
        )

    original = request(first, 2500)
    assert await state.reserve_with_team(original, ms) == (ReserveResult.OK, str(a))
    assert await state.reserve(request(second, 501), ms) == ReserveResult.CUSTOMER_BUDGET
    for value in await valkey.zrange(PENDING, 0, -1):
        if isinstance(value, bytes) and org.encode() in value:
            event = PortalBudgetEvent.model_validate_json(value)
            assert event.scope == "customer_team" and event.entity_id == str(a)
            await valkey.zrem(PENDING, value)
            break
    else:
        raise AssertionError("团队预算不足未产生通知")
    async with portal_db.begin() as conn:
        await conn.execute(
            text("UPDATE member SET customer_team_id=:b WHERE id=:id"),
            {"b": b, "id": UUID(ids[first])},
        )
    await sync.resync_all(now)
    assert await state.reserve(request(second, 501), ms) == ReserveResult.CUSTOMER_BUDGET
    before = request(first, 2500)
    assert await state.reserve_with_team(before, ms) == (ReserveResult.OK, str(b))
    assert await state.release(org, before.hold_id)

    # 模拟 worker 已读取 PG 快照，但还没重建 Valkey 时，原团队的请求完成了结算。
    async def settle_during_sync(
        conn: AsyncConnection, at: datetime
    ) -> dict[str, dict[str, object]]:
        snapshot = await project_customers(conn, at)
        settled = await Settler(portal_db, valkey).settle(
            _event(org, original.hold_id, token_id=first, occurred_at=now)
        )
        assert settled and settled.bill_micros == 2000
        return snapshot

    with monkeypatch.context() as patch:
        patch.setattr(billing_sync, "project_customers", settle_during_sync)
        await sync.resync_all(now)
    async with portal_db.connect() as conn:
        assert await conn.scalar(text("SELECT budget_team_id FROM usage_record")) == a
    for _ in range(2):
        assert await state.reserve(request(second, 1001), ms) == ReserveResult.CUSTOMER_BUDGET
        assert await state.reserve(request(first, 3001), ms) == ReserveResult.CUSTOMER_BUDGET
        pending = request(second, 1000)
        assert await state.reserve(pending, ms) == ReserveResult.OK
        await sync.resync_all(now)
        assert await state.release(org, pending.hold_id)
    # 使用刚签发的另一把 Key，无需先把 Key 逐个同步到团队。
    new_key = replace(request(first, 3000), token_id=str(uuid4()), model="chat-2")
    assert await state.reserve_with_team(new_key, ms) == (ReserveResult.OK, str(b))
    assert await state.release(org, new_key.hold_id)
    async with portal_db.begin() as conn:
        await conn.execute(
            text("UPDATE member SET customer_team_id=NULL WHERE id=:id"), {"id": UUID(ids[first])}
        )
    await sync.resync_all(now)
    assert await state.reserve_with_team(request(first, 3000), ms) == (ReserveResult.OK, None)
    assert await state.reserve(request(first, 1), ms) == ReserveResult.CUSTOMER_BUDGET


async def test_team_points_use_sale_and_late_cash_keeps_original_team(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    from gw_contracts import point_store
    from gw_contracts.events import Reservation

    await _publish_book(portal_db, 1, 1_000_000, T0)
    org = await _org(portal_db, paid=100_000)
    token = await _token(portal_db, org)
    group = uuid4()
    now = T0 + timedelta(days=1)
    ms = int(now.timestamp() * 1000)
    async with portal_db.begin() as conn:
        await conn.execute(
            text("""INSERT INTO customer_team (id,customer_org_id,name,code)
                VALUES (:id,:o,'Team','ops')"""),
            {"id": group, "o": UUID(org)},
        )
        member = str(
            await conn.scalar(
                text("UPDATE member SET customer_team_id=:g RETURNING id"), {"g": group}
            )
        )
        await conn.execute(
            text("""INSERT INTO customer_budget_version
            (customer_org_id,subject_id,is_team,version,period,cap_micros,cap_centipoints,
             webhook,effective_at,operation_id)
            VALUES (:o,:g,true,1,'monthly',4500,25,false,:at,:op)"""),
            dict(o=UUID(org), g=group, at=T0, op=uuid4()),
        )
        await conn.execute(
            text("""INSERT INTO point_policy
                (org,revision,enabled,fallback,addon_first,concurrency,rpm)
            VALUES(:o,1,true,'points',false,0,0)"""),
            {"o": UUID(org)},
        )
        await point_store.order(
            conn, UUID(org), "lot", point_store.Order("gift", 1, 200, days=8), T0
        )
    sync = BillingSync(portal_db, valkey, None)
    await sync.resync_all(now)
    state, worker = sync.state, Settler(portal_db, valkey)
    request = HoldRequest(
        uuid4().hex,
        org,
        "call",
        token,
        1,
        "standard",
        2500,
        600,
        member_id=member,
        model="chat",
        point_units=25,
    )
    assert await state.reserve_with_team(request, ms) == (ReserveResult.POINTS, str(group))
    little = replace(request, hold_id=uuid4().hex, amount_micros=500, point_units=5)
    assert await state.reserve(little, ms) == ReserveResult.POINT_BUDGET
    await sync.resync_all(now)
    assert await state.reserve(little, ms) == ReserveResult.POINT_BUDGET
    result = await worker.settle(_event(org, request.hold_id, token_id=token))
    assert result and result.bill_micros == 0
    await sync.resync_all(now)
    # 原预扣 0.25 点，结算后只扣 0.20 点。退回的 0.05 点可以重新使用。
    assert await state.reserve(replace(little, point_units=6), ms) == ReserveResult.POINT_BUDGET
    assert await state.reserve(little, ms) == ReserveResult.POINTS
    assert await state.release(org, little.hold_id)
    assert await state.reserve(little, ms) == ReserveResult.POINTS
    assert await state.release(org, little.hold_id)
    above = replace(request, hold_id=uuid4().hex, amount_micros=2501)
    assert await state.reserve(above, ms) == ReserveResult.CUSTOMER_BUDGET
    # 回调晚于预扣释放，且成员已离组，事件仍须沿用预扣时的团队。
    async with portal_db.begin() as conn:
        await conn.execute(text("UPDATE point_policy SET enabled=false,revision=2"))
    await sync.resync_all(now)
    late = replace(request, hold_id=uuid4().hex)
    outcome, team_id = await state.reserve_with_team(late, ms)
    assert outcome == ReserveResult.OK and team_id == str(group)
    assert await state.release(org, late.hold_id)
    async with portal_db.begin() as conn:
        await conn.execute(text("UPDATE member SET customer_team_id=NULL"))
    await sync.resync_all(now)
    event = _event(
        org,
        late.hold_id,
        token_id=token,
        price_version=1,
        reservation=Reservation(tier="standard", created_ms=ms, budget_team_id=team_id),
    )
    result = await worker.settle(event)
    assert result and result.bill_micros == 2000
    await sync.resync_all(now)
    async with portal_db.connect() as conn:
        assert (
            await conn.scalar(
                text("SELECT count(*) FROM usage_record WHERE budget_team_id=:g"), {"g": group}
            )
            == 2
        )
    assert await valkey.hget("gw:cm:spend:" + str(group), spend_fields(now)[1]) == b"4000"


async def test_products_intersect_and_follow_membership(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    org = await _org(portal_db, paid=100_000)
    token = await _token(portal_db, org)
    team = uuid4()
    sync = BillingSync(portal_db, valkey, None)
    async with portal_db.begin() as conn:
        await conn.execute(text("UPDATE customer_org SET product_models='{chat,rank,asr}'"))
        await conn.execute(
            text("""INSERT INTO customer_team
            (id,customer_org_id,name,code,product_models)
            VALUES (:id,:org,'test','test','{rank,asr,other}')"""),
            {"id": team, "org": UUID(org)},
        )
        member = str(
            await conn.scalar(
                text("""UPDATE member SET customer_team_id=:id,
            product_models='{chat,rank,other}' RETURNING id"""),
                {"id": team},
            )
        )
    req = HoldRequest(
        uuid4().hex, org, "call", token, 1, "standard", 500, 600, member_id=member, model="rank"
    )
    await sync.resync_all(datetime.now(UTC))
    for model in ("chat", "asr", "other"):
        assert await sync.state.reserve(replace(req, model=model)) == ReserveResult.PRODUCT_DENIED
    assert await sync.state.reserve(req) == ReserveResult.OK
    await sync.state.release(org, req.hold_id)
    async with portal_db.begin() as conn:
        await conn.execute(text("UPDATE member SET customer_team_id=NULL"))
    await sync.resync_all(datetime.now(UTC))
    assert await sync.state.reserve(replace(req, model="chat")) == ReserveResult.OK
    await sync.state.release(org, req.hold_id)
    async with portal_db.begin() as conn:
        await conn.execute(text("DELETE FROM customer_team"))
        await conn.execute(text("UPDATE customer_org SET product_models='{}'"))
    await sync.resync_all(datetime.now(UTC))
    assert await sync.state.reserve(req) == ReserveResult.PRODUCT_DENIED
