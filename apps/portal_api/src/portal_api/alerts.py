"""阈值提醒（方案 5.14）：notify-alerts 任务定期扫描，跌破阈值时通知客户组织。

- 余额不足（balance_low）：没有授信的组织，可消费余额（实付＋赠送−应收）低于阈值。
  阈值由组织管理员自设，未设用平台默认（settings.low_balance_threshold_micros），0 不提醒。
- 授信将用尽（credit_near_limit）：有授信的组织，已用授信（应收）达到额度的
  settings.credit_alert_ratio。
- 套餐将到期（plan_expiring）：订阅在 settings.plan_expiry_notice_days 天内到期，
  且没有同一套餐更晚到期的订阅（已续购的不提醒）。

余额与授信提醒跌破时只发一次（记 *_alerted_at），回到阈值以上清空，下次跌破再发；
套餐每份订阅只提醒一次。只提醒正常状态的组织：冻结、逾期停用另有通知。
每个组织一个事务，锁组织行（SKIP LOCKED），两次运行重叠也不会重复提醒。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from gw_domain.plans import BILLING_TZ
from portal_api import ledger, notifications, risk_alerts, sms
from portal_api.models import CustomerOrg, CustomerOrgStatus, Plan, PlanSubscription
from portal_api.settings import Settings

logger = logging.getLogger("portal_api.alerts")


@dataclass
class AlertRun:
    balance_low: list[uuid.UUID] = field(default_factory=list)
    credit_near_limit: list[uuid.UUID] = field(default_factory=list)
    plan_expiring: list[uuid.UUID] = field(default_factory=list)  # plan_subscription.id
    rearmed: int = 0
    risk_sent: int = 0
    # 处理出错的组织或订阅 id：只回滚这一个，不挡后面的；任务据此失败告警
    failed: list[uuid.UUID] = field(default_factory=list)


def low_balance_threshold(org: CustomerOrg, settings: Settings) -> int:
    if org.low_balance_threshold_micros is not None:
        return org.low_balance_threshold_micros
    return settings.low_balance_threshold_micros


async def _check_org(
    session: AsyncSession, org: CustomerOrg, settings: Settings, now: datetime, run: AlertRun
) -> None:
    current = await ledger.balances(session, org.id)
    run.risk_sent += await risk_alerts.scan_locked(session, org, current, settings, now)
    if org.credit_limit_micros > 0:
        used = current.receivable_micros
        limit = org.credit_limit_micros
        # 比例换成千分比，金额只做整数运算
        permille = round(settings.credit_alert_ratio * 1000)
        if used * 1000 >= limit * permille:
            if org.credit_alerted_at is None:
                await notifications.notify(
                    session,
                    org,
                    "credit_near_limit",
                    {"used": sms.yuan(used), "limit": sms.yuan(limit)},
                )
                org.credit_alerted_at = now
                run.credit_near_limit.append(org.id)
        elif org.credit_alerted_at is not None:
            org.credit_alerted_at = None
            run.rearmed += 1
        return
    threshold = low_balance_threshold(org, settings)
    spendable = current.available(0)
    if threshold > 0 and spendable < threshold:
        if org.low_balance_alerted_at is None:
            await notifications.notify(
                session,
                org,
                "balance_low",
                {"balance": sms.yuan(spendable), "threshold": sms.yuan(threshold)},
            )
            org.low_balance_alerted_at = now
            run.balance_low.append(org.id)
    elif org.low_balance_alerted_at is not None:
        org.low_balance_alerted_at = None
        run.rearmed += 1


async def _scan_orgs(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings, now: datetime, run: AlertRun
) -> None:
    async with sessionmaker() as session:
        org_ids = list(
            await session.scalars(
                select(CustomerOrg.id)
                .where(CustomerOrg.status == CustomerOrgStatus.ACTIVE)
                .order_by(CustomerOrg.id)
            )
        )
    for org_id in org_ids:
        try:
            async with sessionmaker() as session, session.begin():
                org = await session.scalar(
                    select(CustomerOrg)
                    .where(CustomerOrg.id == org_id, CustomerOrg.status == CustomerOrgStatus.ACTIVE)
                    .with_for_update(skip_locked=True)
                )
                if org is not None:
                    await _check_org(session, org, settings, now, run)
        except Exception:
            logger.exception("notify-alerts: customer org %s failed", org_id)
            run.failed.append(org_id)


async def _scan_plans(
    sessionmaker: async_sessionmaker[AsyncSession], settings: Settings, now: datetime, run: AlertRun
) -> None:
    later = aliased(PlanSubscription)
    horizon = now + timedelta(days=settings.plan_expiry_notice_days)
    async with sessionmaker() as session:
        due = list(
            await session.scalars(
                select(PlanSubscription.id)
                .join(CustomerOrg, CustomerOrg.id == PlanSubscription.customer_org_id)
                .where(
                    PlanSubscription.expiry_notified_at.is_(None),
                    PlanSubscription.expires_at > now,
                    PlanSubscription.expires_at <= horizon,
                    CustomerOrg.status == CustomerOrgStatus.ACTIVE,
                    ~exists().where(
                        later.customer_org_id == PlanSubscription.customer_org_id,
                        later.plan_id == PlanSubscription.plan_id,
                        later.expires_at > PlanSubscription.expires_at,
                    ),
                )
                .order_by(PlanSubscription.expires_at)
            )
        )
    for sub_id in due:
        try:
            async with sessionmaker() as session, session.begin():
                sub = await session.scalar(
                    select(PlanSubscription)
                    .where(
                        PlanSubscription.id == sub_id, PlanSubscription.expiry_notified_at.is_(None)
                    )
                    .with_for_update(skip_locked=True)
                )
                if sub is None:
                    continue
                org = await session.get(CustomerOrg, sub.customer_org_id)
                plan = await session.get(Plan, sub.plan_id)
                assert org is not None and plan is not None
                await notifications.notify(
                    session,
                    org,
                    "plan_expiring",
                    {
                        "plan": plan.name,
                        # 有效期左闭右开 [starts_at, expires_at)：最后可用的是到期前一刻那天
                        "expires_on": (sub.expires_at - timedelta(microseconds=1))
                        .astimezone(BILLING_TZ)
                        .date()
                        .isoformat(),
                    },
                )
                sub.expiry_notified_at = now
                run.plan_expiring.append(sub.id)
        except Exception:
            logger.exception("notify-alerts: plan subscription %s failed", sub_id)
            run.failed.append(sub_id)


async def scan(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    *,
    now: datetime | None = None,
) -> AlertRun:
    now = now or datetime.now(UTC)
    run = AlertRun()
    await _scan_orgs(sessionmaker, settings, now, run)
    await _scan_plans(sessionmaker, settings, now, run)
    return run
