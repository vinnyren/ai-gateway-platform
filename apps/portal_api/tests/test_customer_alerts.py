"""阈值提醒（notify-alerts）：余额不足、授信将用尽、套餐将到期；组织管理员设余额提醒阈值。"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts import ledger_store
from gw_domain.ledger import Account, gift, top_up
from portal_api import alerts, notifications, sms
from portal_api.models import (
    CustomerNotification,
    CustomerOrg,
    CustomerOrgStatus,
    Plan,
    PlanSubscription,
    SmsMessage,
)
from portal_api.settings import Settings

SETTINGS = Settings(low_balance_threshold_micros=10_000_000, credit_alert_ratio=0.8)
NOW = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)


async def _org(
    sm: async_sessionmaker[AsyncSession],
    *,
    credit: int = 0,
    status: CustomerOrgStatus = CustomerOrgStatus.ACTIVE,
) -> uuid.UUID:
    async with sm() as session, session.begin():
        org = CustomerOrg(name="甲公司", status=status, credit_limit_micros=credit)
        session.add(org)
        await session.flush()
        return org.id


async def _top_up(sm: async_sessionmaker[AsyncSession], org_id: uuid.UUID, amount: int) -> None:
    async with sm() as session, session.begin():
        await ledger_store.post(
            session,
            top_up(org_id, amount, Account.CLEARING_ALIPAY),
            kind="top_up",
            idempotency_key=f"t:{uuid.uuid4()}",
            actor="test",
            customer_org_id=org_id,
        )


async def _spend(
    sm: async_sessionmaker[AsyncSession], org_id: uuid.UUID, amount: int, credit: int = 0
) -> None:
    async with sm() as session, session.begin():
        await ledger_store.consume(
            session, org_id, credit, amount, idempotency_key=f"c:{uuid.uuid4()}", actor="test"
        )


async def _kinds(sm: async_sessionmaker[AsyncSession], org_id: uuid.UUID) -> list[str]:
    async with sm() as session:
        rows = await session.scalars(
            select(CustomerNotification.kind)
            .where(CustomerNotification.customer_org_id == org_id)
            .order_by(CustomerNotification.created_at)
        )
        return list(rows)


async def test_low_balance_alerts_once_and_rearms_after_top_up(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org_id = await _org(sessionmaker)
    await _top_up(sessionmaker, org_id, 50_000_000)
    run = await alerts.scan(sessionmaker, SETTINGS, now=NOW)
    assert run.balance_low == [] and await _kinds(sessionmaker, org_id) == []

    # 实付 3 元 + 赠送 2 元 = 5 元，低于 10 元
    await _spend(sessionmaker, org_id, 47_000_000)
    async with sessionmaker() as session, session.begin():
        await ledger_store.post(
            session,
            gift(org_id, 2_000_000),
            kind="gift",
            idempotency_key=f"g:{org_id}",
            actor="test",
            customer_org_id=org_id,
        )
    run = await alerts.scan(sessionmaker, SETTINGS, now=NOW)
    assert run.balance_low == [org_id]
    async with sessionmaker() as session:
        notice = await session.scalar(
            select(CustomerNotification).where(CustomerNotification.customer_org_id == org_id)
        )
        assert notice is not None
        assert notice.title == "余额不足 ¥10.00"
        assert "可用余额 ¥5.00" in notice.body
    # 仍在阈值以下：不重复提醒
    assert (await alerts.scan(sessionmaker, SETTINGS, now=NOW)).balance_low == []

    # 充值回到阈值以上后重新计，再跌破再提醒
    await _top_up(sessionmaker, org_id, 20_000_000)
    run = await alerts.scan(sessionmaker, SETTINGS, now=NOW)
    assert (run.balance_low, run.rearmed) == ([], 1)
    await _spend(sessionmaker, org_id, 20_000_000)
    assert (await alerts.scan(sessionmaker, SETTINGS, now=NOW)).balance_low == [org_id]
    assert await _kinds(sessionmaker, org_id) == ["balance_low", "balance_low"]


async def test_credit_orgs_get_credit_alert_not_balance_alert(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    credit = 100_000_000
    org_id = await _org(sessionmaker, credit=credit)
    await _spend(sessionmaker, org_id, 70_000_000, credit)
    run = await alerts.scan(sessionmaker, SETTINGS, now=NOW)
    # 余额为 0 但有授信：不发余额不足；授信已用 70% 未到 80%
    assert (run.balance_low, run.credit_near_limit) == ([], [])

    await _spend(sessionmaker, org_id, 15_000_000, credit)
    assert (await alerts.scan(sessionmaker, SETTINGS, now=NOW)).credit_near_limit == [org_id]
    assert (await alerts.scan(sessionmaker, SETTINGS, now=NOW)).credit_near_limit == []
    async with sessionmaker() as session:
        notice = await session.scalar(
            select(CustomerNotification).where(CustomerNotification.customer_org_id == org_id)
        )
        assert notice is not None and "已用 ¥85.00，额度 ¥100.00" in notice.body


async def test_inactive_orgs_and_disabled_threshold_are_skipped(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    frozen = await _org(sessionmaker, status=CustomerOrgStatus.FROZEN)
    pending = await _org(sessionmaker, status=CustomerOrgStatus.PENDING)
    opted_out = await _org(sessionmaker)
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE customer_org SET low_balance_threshold_micros = 0 WHERE id = :id"),
            {"id": opted_out},
        )
    run = await alerts.scan(sessionmaker, SETTINGS, now=NOW)
    assert not {frozen, pending, opted_out} & set(run.balance_low)


async def _plan(sm: async_sessionmaker[AsyncSession], code: str) -> uuid.UUID:
    async with sm() as session, session.begin():
        plan = Plan(code=code, name="月度 GPT 包", price_micros=0, duration_days=30, buckets=[])
        session.add(plan)
        await session.flush()
        return plan.id


async def _subscribe(
    sm: async_sessionmaker[AsyncSession],
    org_id: uuid.UUID,
    plan_id: uuid.UUID,
    expires_at: datetime,
) -> uuid.UUID:
    async with sm() as session, session.begin():
        sub = PlanSubscription(
            customer_org_id=org_id,
            plan_id=plan_id,
            price_micros=0,
            starts_at=expires_at - timedelta(days=30),
            expires_at=expires_at,
            created_by="test",
        )
        session.add(sub)
        await session.flush()
        return sub.id


async def test_plan_expiry_notified_once_unless_renewed(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org_id = await _org(sessionmaker)
    await _top_up(sessionmaker, org_id, 50_000_000)
    plan_id = await _plan(sessionmaker, f"p-{uuid.uuid4().hex[:8]}")
    # 北京时间 12-21 00:00 到期：最后可用的是 12-20
    due = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
    soon = await _subscribe(sessionmaker, org_id, plan_id, due)
    other = await _plan(sessionmaker, f"q-{uuid.uuid4().hex[:8]}")
    await _subscribe(sessionmaker, org_id, other, NOW + timedelta(days=10))  # 远未到期

    run = await alerts.scan(sessionmaker, SETTINGS, now=NOW)
    assert run.plan_expiring == [soon]
    async with sessionmaker() as session:
        notice = await session.scalar(
            select(CustomerNotification).where(CustomerNotification.customer_org_id == org_id)
        )
        assert notice is not None
        assert notice.title == "套餐「月度 GPT 包」即将到期"
        assert "有效期至 2026-12-20" in notice.body
    assert (await alerts.scan(sessionmaker, SETTINGS, now=NOW)).plan_expiring == []

    # 已续购（同一套餐有更晚到期的订阅）的不提醒
    renewed_org = await _org(sessionmaker)
    await _subscribe(sessionmaker, renewed_org, plan_id, due)
    await _subscribe(sessionmaker, renewed_org, plan_id, due + timedelta(days=30))
    assert (await alerts.scan(sessionmaker, SETTINGS, now=NOW)).plan_expiring == []


async def test_optional_sms_template_skipped_when_not_registered(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    org_id = await _org(sessionmaker)
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text(
                "UPDATE customer_org SET contact_phone = '13800138000',"
                " contact_phone_verified_at = now() WHERE id = :id"
            ),
            {"id": org_id},
        )
    await alerts.scan(sessionmaker, SETTINGS, now=NOW)

    class _Blend:
        config = SimpleNamespace(templates={"frozen": "SMS_1"})

    class _Gateway:
        def blends(self) -> list[_Blend]:
            return [_Blend()]

        async def send(self, *args: object) -> object:
            raise AssertionError("未报备的模板不该发送")

    service = sms.Sms(cast(Any, _Gateway()), cast(Any, None), SETTINGS)
    # 短信入队时 next_attempt_at 取数据库当前时间，投递时刻须以真实时钟为准，不能用固定的 NOW
    run = await sms.deliver(sessionmaker, service, now=datetime.now(UTC) + timedelta(minutes=1))
    assert (run.sent, run.skipped) == (0, 1)
    async with sessionmaker() as session:
        message = await session.scalar(
            select(SmsMessage).where(SmsMessage.customer_org_id == org_id)
        )
        assert message is not None
        assert (message.template, message.status, message.error) == (
            "balance_low",
            "skipped",
            "未报备短信模板 balance_low",
        )


async def test_org_admin_sets_low_balance_threshold(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": "乙公司", "display_name": "gus"},
        headers=idp.customer_headers("gus"),
    )
    org_id = r.json()["id"]
    url = f"/api/v1/customer-orgs/{org_id}/notification-settings"
    admin = idp.customer_headers("gus")
    r = await client.get(url, headers=admin)
    assert r.status_code == 200, r.text
    default = r.json()["default_low_balance_threshold_micros"]
    assert r.json()["low_balance_threshold_micros"] is None
    assert r.json()["effective_low_balance_threshold_micros"] == default
    assert r.json()["low_balance_applies"] is True

    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/members",
        json={"idp_subject": "gus-dev", "display_name": "dev", "role": "org_member"},
        headers=admin,
    )
    assert r.status_code == 201
    member = idp.customer_headers("gus-dev")
    assert (await client.get(url, headers=member)).status_code == 200
    body = {"low_balance_threshold_micros": 200_000_000}
    assert (await client.put(url, json=body, headers=member)).status_code == 403
    ops = idp.headers("ops-1", ["operations"])
    assert (await client.put(url, json=body, headers=ops)).status_code == 403
    bad = {"low_balance_threshold_micros": -1}
    assert (await client.put(url, json=bad, headers=admin)).status_code == 422

    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE customer_org SET low_balance_alerted_at = now() WHERE id = :id"),
            {"id": uuid.UUID(org_id)},
        )
    r = await client.put(url, json=body, headers=admin)
    assert r.status_code == 200, r.text
    assert r.json()["effective_low_balance_threshold_micros"] == 200_000_000
    async with sessionmaker() as session:
        org = await session.get(CustomerOrg, uuid.UUID(org_id))
        assert org is not None
        # 改了阈值重新计提醒
        assert (org.low_balance_threshold_micros, org.low_balance_alerted_at) == (200_000_000, None)
        actions = list(
            await session.scalars(
                text(
                    "SELECT action FROM audit_log WHERE resource_id = :id"
                    " AND action = 'customer_org.notification_settings'"
                ),
                {"id": org_id},
            )
        )
        assert len(actions) == 1
    # 恢复平台默认
    r = await client.put(url, json={"low_balance_threshold_micros": None}, headers=admin)
    assert r.json()["effective_low_balance_threshold_micros"] == default


async def test_long_plan_name_is_truncated_and_failures_do_not_block_others(
    sessionmaker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    org_id = await _org(sessionmaker)
    await _top_up(sessionmaker, org_id, 50_000_000)
    due = NOW + timedelta(days=1)
    async with sessionmaker() as session, session.begin():
        plan = Plan(code="long", name="长" * 200, price_micros=0, duration_days=30, buckets=[])
        session.add(plan)
        await session.flush()
        long_plan = plan.id
    long_sub = await _subscribe(sessionmaker, org_id, long_plan, due)

    # 第一份订阅出错只回滚它自己，后面的照常提醒，任务记 failed
    other_org = await _org(sessionmaker)
    await _top_up(sessionmaker, other_org, 50_000_000)
    other_sub = await _subscribe(
        sessionmaker, other_org, await _plan(sessionmaker, "short"), due + timedelta(hours=1)
    )
    real_notify = notifications.notify
    calls = 0

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")
        return await real_notify(*args, **kwargs)

    monkeypatch.setattr(notifications, "notify", flaky)
    run = await alerts.scan(sessionmaker, SETTINGS, now=NOW)
    assert (run.failed, run.plan_expiring) == ([long_sub], [other_sub])

    monkeypatch.setattr(notifications, "notify", real_notify)
    run = await alerts.scan(sessionmaker, SETTINGS, now=NOW)
    assert (run.failed, run.plan_expiring) == ([], [long_sub])
    async with sessionmaker() as session:
        notice = await session.scalar(
            select(CustomerNotification).where(CustomerNotification.customer_org_id == org_id)
        )
        assert notice is not None
        assert len(notice.title) == notifications.TITLE_MAX and notice.title.endswith("…")
        assert "长" * 200 in notice.body
