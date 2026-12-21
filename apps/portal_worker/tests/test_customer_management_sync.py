"""TC-CUS-02 实际 PostgreSQL 与 Valkey 的预算、迟到结算、周期切换。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import redis.asyncio as redis
from customer_receiver import receive_budget
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from worker_billing import T0, _event, _org, _publish_book, _token

from gw_contracts.billing_state import HoldRequest, ReserveResult
from gw_contracts.customer_management import (
    AUTH_PREFIX,
    ISOLATION,
    PENDING,
    PortalBudgetEvent,
    PortalIdentity,
)
from portal_worker.billing_sync import BillingSync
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
