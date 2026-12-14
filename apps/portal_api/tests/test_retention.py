"""留存清理（方案 11.3）：结算明细 90 天、内容安全命中 6 个月。"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from portal_api.models import (
    ApiToken,
    AuditLog,
    CustomerOrg,
    EntitlementBucket,
    Member,
    ModerationEvent,
    Plan,
    PlanSubscription,
    UsageRecord,
)
from portal_api.retention import prune_moderation_events, prune_usage_records

NOW = datetime(2027, 6, 15, 12, tzinfo=UTC)
OLD = NOW - timedelta(days=91)


def _record(
    org: uuid.UUID, token: str, call: str, at: datetime, bill: int, **kw: object
) -> UsageRecord:
    return UsageRecord(
        settle_key=f"usage:{call}",
        call_id=call,
        customer_org_id=org,
        token_id=token,
        model="chat",
        channel_id="chan-a",
        usage={"input_tokens": 10},
        usage_source="upstream",
        succeeded=True,
        price_tier="standard",
        bill_micros=bill,
        spend_day=at.date(),
        occurred_at=at,
        **kw,
    )


async def _archive(ch: ClickHouse, org: uuid.UUID, token: str, *calls: str) -> None:
    await ch.insert(
        "usage_event",
        [
            {
                "call_id": call,
                "occurred_at": OLD.strftime("%Y-%m-%d %H:%M:%S.000"),
                "principal_kind": "customer_org",
                "principal_id": str(org),
                "token_id": token,
                "model": "chat",
                "channel_id": "chan-a",
                "input_tokens": 10,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "cost_micros": 1,
                "bill_micros": 1,
                "succeeded": True,
                "usage_source": "upstream",
                "schema_version": 1,
            }
            for call in calls
        ],
    )


async def test_prune_usage_records(
    sessionmaker: async_sessionmaker[AsyncSession], ch: ClickHouse
) -> None:
    async with sessionmaker() as session, session.begin():
        org = CustomerOrg(name="acme")
        session.add(org)
        await session.flush()
        member = Member(customer_org_id=org.id, idp_subject="m", display_name="M")
        session.add(member)
        await session.flush()
        token = ApiToken(
            id=uuid.uuid4(), customer_org_id=org.id, member_id=member.id, alias="k", models=[]
        )
        plan = Plan(code="p", name="P", price_micros=1, duration_days=365, buckets=[])
        session.add_all([token, plan])
        await session.flush()
        live = PlanSubscription(
            customer_org_id=org.id,
            plan_id=plan.id,
            price_micros=1,
            starts_at=NOW - timedelta(days=200),
            expires_at=NOW + timedelta(days=165),
            created_by="t",
        )
        ended = PlanSubscription(
            customer_org_id=org.id,
            plan_id=plan.id,
            price_micros=1,
            starts_at=NOW - timedelta(days=400),
            expires_at=NOW - timedelta(days=35),
            created_by="t",
        )
        session.add_all([live, ended])
        await session.flush()
        buckets = {}
        for name, sub in (("live", live), ("ended", ended)):
            bucket = EntitlementBucket(
                subscription_id=sub.id,
                customer_org_id=org.id,
                position=0,
                models=["chat"],
                unit="tokens",
                limit_value=1000,
                window="total",
            )
            session.add(bucket)
            await session.flush()
            buckets[name] = bucket.id
        tid = str(token.id)
        session.add_all(
            [
                _record(org.id, tid, "old-1", OLD, 300),
                _record(org.id, tid, "old-2", OLD, 200),
                _record(org.id, tid, "old-missing", OLD, 50),  # ClickHouse 里还没有
                _record(org.id, tid, "recent", NOW - timedelta(days=89), 70),
                _record(
                    org.id,
                    tid,
                    "old-live-plan",
                    OLD,
                    0,
                    plan_bucket_id=buckets["live"],
                    plan_field="all",
                    plan_units=5,
                ),
                _record(
                    org.id,
                    tid,
                    "old-ended-plan",
                    OLD,
                    0,
                    plan_bucket_id=buckets["ended"],
                    plan_field="all",
                    plan_units=5,
                ),
                # 明细已归档出 ClickHouse（长期套餐过期后才轮到清理）：归档索引里有
                _record(org.id, tid, "old-cold", OLD, 25),
            ]
        )
    await _archive(ch, org.id, tid, "old-1", "old-2", "old-live-plan", "old-ended-plan", "recent")
    await ch.insert("usage_archive_call", [{"call_id": "old-cold", "month": 202503}])

    report = await prune_usage_records(sessionmaker, ch, now=NOW, batch=2)
    assert report.deleted == 4
    assert report.missing == ["old-missing"]

    async with sessionmaker() as session:
        left = set(await session.scalars(select(UsageRecord.call_id)))
        assert left == {"old-missing", "recent", "old-live-plan"}
        saved = await session.get(ApiToken, token.id)
        assert saved is not None and saved.pruned_spend_micros == 525
        audits = await session.scalar(
            select(func.count()).where(AuditLog.action == "usage_record.prune")
        )
        assert audits == 3  # batch=2：old-1＋old-2、old-ended-plan、old-cold 三批有删除

    with pytest.raises(ValueError):  # 太短会删掉月限额、月结还要用的明细
        await prune_usage_records(sessionmaker, ch, now=NOW, days=30)

    # 幂等：再跑一次不再删除，累计消费不重复累加
    again = await prune_usage_records(sessionmaker, ch, now=NOW)
    assert again.deleted == 0
    async with sessionmaker() as session:
        saved = await session.get(ApiToken, token.id)
        assert saved is not None and saved.pruned_spend_micros == 525


async def test_prune_moderation_events(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with sessionmaker() as session, session.begin():
        org = CustomerOrg(name="acme")
        session.add(org)
        await session.flush()
        for i, at in enumerate(
            (datetime(2026, 12, 14, tzinfo=UTC), datetime(2026, 12, 15, 1, tzinfo=UTC), NOW)
        ):
            session.add(
                ModerationEvent(
                    event_id=f"e{i}",
                    call_id=f"c{i}",
                    customer_org_id=org.id,
                    token_id="t",
                    model="chat",
                    stage="input",
                    labels=["x"],
                    provider="keyword",
                    occurred_at=at,
                )
            )

    report = await prune_moderation_events(sessionmaker, now=NOW)  # 6 个月前 = 2026-12-15
    assert report.deleted == 1
    async with sessionmaker() as session:
        assert set(await session.scalars(select(ModerationEvent.event_id))) == {"e1", "e2"}
