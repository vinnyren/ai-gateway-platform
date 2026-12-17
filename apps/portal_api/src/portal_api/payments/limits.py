"""单日充值与退款上限（上线准备 R-4，资金风控）。

按客户组织、按北京时间自然日累计；上限是平台参数（platform_setting，修改入审计），0 表示不限。

- 充值：当日新建的线上支付单与对公转账回单，金额按下单金额计；已关单、已驳回的不计。
  兑换码不计：它不是现金入口，面额由发码审批控制。
- 退款：当日申请的退款单，客户自助与财务代发都计；已驳回的不计。

累计前先锁客户组织行，同一组织的并发下单与退款申请排队，不会一起越过上限。
超限的请求被拒绝（409），拒绝本身记一条审计：先回滚本次请求已做的修改，再单独提交这条审计。
"""

import uuid
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.payments import OrderStatus, RefundStatus
from gw_domain.plans import BILLING_TZ
from portal_api import audit, platform_settings
from portal_api.models import PaymentOrder, RefundOrder

MICROS_PER_YUAN = 1_000_000
TOPUP_DAILY = "payment.topup_daily_limit_micros"
REFUND_DAILY = "refund.daily_limit_micros"
DEFAULT_TOPUP_DAILY = 200_000 * MICROS_PER_YUAN  # 20 万元
DEFAULT_REFUND_DAILY = 50_000 * MICROS_PER_YUAN  # 5 万元

_TOPUP_EXCLUDED = (OrderStatus.CLOSED.value, OrderStatus.REJECTED.value)


def _today() -> tuple[datetime, datetime]:
    now = datetime.now(BILLING_TZ)
    start = datetime(now.year, now.month, now.day, tzinfo=BILLING_TZ)
    return start, start + timedelta(days=1)


async def topup_limit(session: AsyncSession) -> int:
    return await platform_settings.get_int(session, TOPUP_DAILY, DEFAULT_TOPUP_DAILY)


async def refund_limit(session: AsyncSession) -> int:
    return await platform_settings.get_int(session, REFUND_DAILY, DEFAULT_REFUND_DAILY)


async def set_limits(
    session: AsyncSession, actor: audit.Actor, topup_micros: int, refund_micros: int, note: str
) -> tuple[int, int]:
    """两项一起改；没变的那项不写审计。调用方提交。"""
    if topup_micros != await topup_limit(session):
        await platform_settings.set_int(
            session, actor, TOPUP_DAILY, topup_micros, DEFAULT_TOPUP_DAILY, note
        )
    if refund_micros != await refund_limit(session):
        await platform_settings.set_int(
            session, actor, REFUND_DAILY, refund_micros, DEFAULT_REFUND_DAILY, note
        )
    return topup_micros, refund_micros


async def topped_up_today(session: AsyncSession, org_id: uuid.UUID) -> int:
    start, end = _today()
    total = await session.scalar(
        select(func.coalesce(func.sum(PaymentOrder.amount_micros), 0)).where(
            PaymentOrder.customer_org_id == org_id,
            PaymentOrder.created_at >= start,
            PaymentOrder.created_at < end,
            PaymentOrder.status.not_in(_TOPUP_EXCLUDED),
        )
    )
    return int(total or 0)


async def refunded_today(session: AsyncSession, org_id: uuid.UUID) -> int:
    start, end = _today()
    total = await session.scalar(
        select(func.coalesce(func.sum(RefundOrder.amount_micros), 0)).where(
            RefundOrder.customer_org_id == org_id,
            RefundOrder.created_at >= start,
            RefundOrder.created_at < end,
            RefundOrder.status != RefundStatus.REJECTED.value,
        )
    )
    return int(total or 0)


async def check_topup(
    session: AsyncSession, actor: audit.Actor, org_id: uuid.UUID, amount_micros: int, channel: str
) -> None:
    """超限抛 409，并已提交一条拒绝审计。

    起决定作用的检查须在锁住客户组织行（FOR UPDATE）之后做；不加锁调用只用于提前拒绝
    （如上传转账回单之前），之后下单时仍会在锁内再查一次。
    """
    limit = await topup_limit(session)
    if limit <= 0:
        return
    used = await topped_up_today(session, org_id)
    if used + amount_micros > limit:
        await _reject(
            session,
            actor,
            "payment.limit_exceeded",
            org_id,
            {"channel": channel, "amount_micros": amount_micros},
            used,
            limit,
            "daily top-up limit",
        )


async def check_refund(
    session: AsyncSession, actor: audit.Actor, org_id: uuid.UUID, amount_micros: int, route: str
) -> None:
    """调用前须已锁客户组织行（FOR UPDATE）。超限抛 409，并已提交一条拒绝审计。"""
    limit = await refund_limit(session)
    if limit <= 0:
        return
    used = await refunded_today(session, org_id)
    if used + amount_micros > limit:
        await _reject(
            session,
            actor,
            "refund.limit_exceeded",
            org_id,
            {"route": route, "amount_micros": amount_micros},
            used,
            limit,
            "daily refund limit",
        )


async def _reject(
    session: AsyncSession,
    actor: audit.Actor,
    action: str,
    org_id: uuid.UUID,
    attempt: dict[str, object],
    used: int,
    limit: int,
    what: str,
) -> None:
    await session.rollback()
    await audit.append(
        session,
        actor,
        action,
        "customer_org",
        str(org_id),
        after=attempt | {"used_micros": used, "limit_micros": limit},
    )
    await session.commit()
    raise HTTPException(
        status.HTTP_409_CONFLICT,
        f"{what} exceeded: {_yuan(used)} of {_yuan(limit)} CNY already used today",
    )


def _yuan(micros: int) -> str:
    return f"{micros / MICROS_PER_YUAN:,.2f}"
