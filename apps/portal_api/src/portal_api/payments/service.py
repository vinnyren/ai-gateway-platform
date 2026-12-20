"""资金入口的业务流程（方案 5.8、7.3）：下单、回调入账、主动查单、对公转账、兑换码、退款。

入账一律走 credit()：在持有支付单行锁的事务里 paid → 记账（待清算 → 实付余额）→ credited，
账本幂等键 pay:<商户订单号>，支付单 out_trade_no 与 (渠道, 渠道交易号) 都唯一，所以重复回调、
回调与查单并发都只会入账一次。金额与下单不符的单挂起（suspended），由财务核实后经审批入账。
"""

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts import ledger_store
from gw_domain.ledger import Account, refund_freeze, refund_payout, refund_release, top_up
from gw_domain.payments import (
    CLEARING,
    Channel,
    OrderStatus,
    PaymentError,
    RefundRoute,
    RefundStatus,
    can_move,
    check_amount,
    new_out_trade_no,
)
from gw_domain.plans import BILLING_TZ
from portal_api import audit, ledger, notifications, sms
from portal_api.customer import load_org
from portal_api.models import (
    Approval,
    ApprovalStatus,
    CustomerOrgStatus,
    LedgerAccount,
    LedgerEntry,
    LedgerTxn,
    LedgerTxnKind,
    PaymentOrder,
    RefundOrder,
)
from portal_api.payments import limits
from portal_api.payments.base import (
    BillKind,
    BillRow,
    Notice,
    PaymentChannelError,
    PaymentGateway,
    TradeState,
)
from portal_api.payments.sandbox import SandboxGateway

logger = logging.getLogger("portal_api.payments")

ONLINE = (Channel.ALIPAY, Channel.WECHAT, Channel.SANDBOX)


def order_state(order: PaymentOrder) -> dict[str, Any]:
    return {
        "out_trade_no": order.out_trade_no,
        "customer_org_id": str(order.customer_org_id),
        "channel": order.channel,
        "amount_micros": order.amount_micros,
        "status": order.status,
        "provider_trade_no": order.provider_trade_no,
        "paid_amount_micros": order.paid_amount_micros,
    }


def refund_state(refund: RefundOrder) -> dict[str, Any]:
    return {
        "customer_org_id": str(refund.customer_org_id),
        "amount_micros": refund.amount_micros,
        "route": refund.route,
        "payment_order_id": str(refund.payment_order_id) if refund.payment_order_id else None,
        "status": refund.status,
    }


def _http(exc: PaymentError) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


def validate_amount(amount_micros: int) -> None:
    try:
        check_amount(amount_micros)
    except PaymentError as exc:
        raise _http(exc) from exc


async def _usable_org(session: AsyncSession, org_id: uuid.UUID, *, lock: bool = False) -> Any:
    org = await load_org(session, org_id, lock=lock, share=not lock)
    if org.status == CustomerOrgStatus.CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, "customer org is closed")
    return org


# ---- 支付单 ----


async def new_order(
    session: AsyncSession,
    actor: audit.Actor,
    org_id: uuid.UUID,
    channel: Channel,
    amount_micros: int,
    *,
    order_status: OrderStatus = OrderStatus.CREATED,
    voucher_key: str | None = None,
    payer_note: str | None = None,
    order_id: uuid.UUID | None = None,
) -> PaymentOrder:
    validate_amount(amount_micros)
    await _usable_org(session, org_id, lock=True)  # 锁组织行：单日充值上限按组织累计
    await limits.check_topup(session, actor, org_id, amount_micros, channel.value)
    order = PaymentOrder(
        id=order_id or uuid.uuid4(),
        out_trade_no=new_out_trade_no(datetime.now(BILLING_TZ)),
        customer_org_id=org_id,
        channel=channel.value,
        amount_micros=amount_micros,
        status=order_status.value,
        voucher_key=voucher_key,
        payer_note=payer_note,
        created_by=actor.subject,
    )
    session.add(order)
    await session.flush()
    await audit.append(
        session, actor, "payment.create", "payment_order", str(order.id), after=order_state(order)
    )
    return order


async def lock_order(session: AsyncSession, *, out_trade_no: str) -> PaymentOrder | None:
    order: PaymentOrder | None = await session.scalar(
        select(PaymentOrder).where(PaymentOrder.out_trade_no == out_trade_no).with_for_update()
    )
    return order


async def credit(
    session: AsyncSession,
    actor: audit.Actor,
    order: PaymentOrder,
    *,
    provider_trade_no: str | None,
    amount_micros: int,
    approval_id: uuid.UUID | None = None,
) -> None:
    """持有支付单行锁时调用：paid → 记账 → credited，同一事务。"""
    current = OrderStatus(order.status)
    if not can_move(current, OrderStatus.PAID):
        raise HTTPException(status.HTTP_409_CONFLICT, f"payment order is {current}")
    before = order_state(order)
    now = datetime.now(UTC)
    order.status = OrderStatus.PAID.value
    order.provider_trade_no = provider_trade_no or order.provider_trade_no
    order.paid_amount_micros = amount_micros
    order.paid_at = order.paid_at or now
    posted = await ledger.post(
        session,
        top_up(order.customer_org_id, amount_micros, CLEARING[Channel(order.channel)]),
        kind=LedgerTxnKind.TOP_UP,
        idempotency_key=f"pay:{order.out_trade_no}",
        actor=actor.subject,
        customer_org_id=order.customer_org_id,
        approval_id=approval_id,
        memo=f"{order.channel} {order.out_trade_no}",
    )
    order.status = OrderStatus.CREDITED.value
    order.ledger_txn_id = posted.txn_id
    order.credited_at = now
    if approval_id is not None:
        order.approval_id = approval_id
    await session.flush()
    await audit.append(
        session,
        actor,
        "payment.credit",
        "payment_order",
        str(order.id),
        before=before,
        after=order_state(order),
    )
    await notifications.notify(
        session,
        await load_org(session, order.customer_org_id),
        "top_up_credited",
        {"amount": sms.yuan(amount_micros)},
    )


async def apply_notice(
    session: AsyncSession, actor: audit.Actor, channel: Channel, notice: Notice
) -> str:
    """渠道确认已付（回调或查单）。

    返回 credited / duplicate / suspended / ignored / unknown。
    """
    order = await lock_order(session, out_trade_no=notice.out_trade_no)
    if order is None or order.channel != channel.value:
        logger.error("payment notice for unknown order %s via %s", notice.out_trade_no, channel)
        return "unknown"
    if channel == Channel.SANDBOX:
        await SandboxGateway.capture(session, notice)
    current = OrderStatus(order.status)
    if current is OrderStatus.CREDITED:
        if order.provider_trade_no != notice.provider_trade_no:
            logger.error(
                "order %s credited with %s but notified %s",
                order.out_trade_no,
                order.provider_trade_no,
                notice.provider_trade_no,
            )
        return "duplicate"
    if not notice.paid:
        return "ignored"
    if current is OrderStatus.SUSPENDED:
        return "suspended"
    if notice.amount_micros != order.amount_micros or current is OrderStatus.CLOSED:
        before = order_state(order)
        order.status = OrderStatus.SUSPENDED.value
        order.provider_trade_no = notice.provider_trade_no
        order.paid_amount_micros = notice.amount_micros
        order.paid_at = datetime.now(UTC)
        await session.flush()
        await audit.append(
            session,
            actor,
            "payment.suspend",
            "payment_order",
            str(order.id),
            before=before,
            after=order_state(order),
            note="amount mismatch" if current is not OrderStatus.CLOSED else "paid after close",
        )
        logger.error("payment order %s suspended: %s", order.out_trade_no, order_state(order))
        return "suspended"
    await credit(
        session,
        actor,
        order,
        provider_trade_no=notice.provider_trade_no,
        amount_micros=notice.amount_micros,
    )
    return "credited"


async def _pending_approval(session: AsyncSession, target_type: str, target_id: str) -> bool:
    found = await session.scalar(
        select(func.count())
        .select_from(Approval)
        .where(
            Approval.target_type == target_type,
            Approval.target_id == target_id,
            Approval.status == ApprovalStatus.PENDING,
        )
    )
    return bool(found)


async def reject_order(
    session: AsyncSession, actor: audit.Actor, order_id: uuid.UUID, note: str
) -> PaymentOrder:
    """财务驳回对公转账（submitted → rejected）或关闭挂起单（suspended → closed）。"""
    order = await session.get(PaymentOrder, order_id, with_for_update=True, populate_existing=True)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "payment order not found")
    target = {
        OrderStatus.SUBMITTED: OrderStatus.REJECTED,
        OrderStatus.SUSPENDED: OrderStatus.CLOSED,
    }.get(OrderStatus(order.status))
    if target is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"payment order is {order.status}")
    if await _pending_approval(session, "payment_order", str(order.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "a credit approval is pending")
    before = order_state(order)
    order.status = target.value
    await audit.append(
        session,
        actor,
        "payment.reject",
        "payment_order",
        str(order.id),
        before=before,
        after=order_state(order),
        note=note,
    )
    return order


# ---- 主动查单 ----


@dataclass(slots=True)
class PollResult:
    credited: int = 0
    suspended: int = 0
    closed: int = 0
    pending: int = 0
    failed: int = 0


async def poll_pending(
    sessionmaker: async_sessionmaker[AsyncSession],
    gateways: Mapping[Channel, PaymentGateway],
    *,
    now: datetime | None = None,
    query_after_s: int = 300,
    close_after_s: int = 86_400,
    limit: int = 200,
    only_trade: str | None = None,
) -> PollResult:
    """回调 5 分钟未到的单主动查一次；超过 close_after_s 仍未付的本地关单。"""
    now = now or datetime.now(UTC)
    actor = audit.Actor(subject="system:payment-poll", realm="system")
    result = PollResult()
    async with sessionmaker() as session:
        orders = list(
            await session.scalars(
                select(PaymentOrder)
                .where(
                    PaymentOrder.status == OrderStatus.CREATED.value,
                    PaymentOrder.channel.in_([c.value for c in gateways]),
                    *([PaymentOrder.out_trade_no == only_trade] if only_trade else []),
                    PaymentOrder.created_at <= now - timedelta(seconds=query_after_s),
                )
                # 最久没查过的先查：积压超过 limit 时轮流覆盖，查单持续失败的单不会饿死后面的单
                .order_by(PaymentOrder.last_queried_at.asc().nulls_first(), PaymentOrder.created_at)
                .limit(limit)
            )
        )
    for order in orders:
        channel = Channel(order.channel)
        try:
            provider = gateways[channel]
            if isinstance(provider, SandboxGateway):
                provider = provider.bound(sessionmaker)
            trade = await provider.query(order.out_trade_no)
        except PaymentChannelError as exc:
            logger.warning("query %s failed: %s", order.out_trade_no, exc)
            result.failed += 1
            async with sessionmaker() as session, session.begin():
                await session.execute(
                    update(PaymentOrder)
                    .where(
                        PaymentOrder.id == order.id,
                        PaymentOrder.status == OrderStatus.CREATED.value,
                    )
                    .values(last_queried_at=now)
                )
            continue
        async with sessionmaker() as session, session.begin():
            if trade.state is TradeState.PAID:
                outcome = await apply_notice(
                    session,
                    actor,
                    channel,
                    Notice(
                        order.out_trade_no,
                        trade.provider_trade_no or "",
                        trade.amount_micros or 0,
                        paid=True,
                    ),
                )
                result.credited += outcome == "credited"
                result.suspended += outcome == "suspended"
                continue
            locked = await lock_order(session, out_trade_no=order.out_trade_no)
            if locked is None or locked.status != OrderStatus.CREATED.value:
                continue
            expired = locked.created_at <= now - timedelta(seconds=close_after_s)
            if trade.state is TradeState.CLOSED or expired:
                before = order_state(locked)
                locked.status = OrderStatus.CLOSED.value
                await audit.append(
                    session,
                    actor,
                    "payment.close",
                    "payment_order",
                    str(locked.id),
                    before=before,
                    after=order_state(locked),
                    note="closed by channel" if trade.state is TradeState.CLOSED else "expired",
                )
                result.closed += 1
            else:
                locked.last_queried_at = now
                result.pending += 1
    return result


# ---- 退款 ----


def _received(order: PaymentOrder) -> int:
    """与 payment_order_refund_bounded 一致，历史单缺少实收时才沿用下单额。"""
    return order.amount_micros if order.paid_amount_micros is None else order.paid_amount_micros


def _check_refund_limit(order: PaymentOrder, amount: int) -> None:
    if order.refunded_micros + amount > _received(order):
        raise HTTPException(status.HTTP_409_CONFLICT, "refund exceeds the payment")


async def request_refund(
    session: AsyncSession,
    actor: audit.Actor,
    org_id: uuid.UUID,
    amount_micros: int,
    route: RefundRoute,
    reason: str,
    *,
    payment_order_id: uuid.UUID | None = None,
    bank_account: dict[str, str] | None = None,
) -> RefundOrder:
    """客户申请退款：只退实付余额，金额立即冻结到「退款中」。调用方提交。"""
    validate_amount(amount_micros)
    org = await _usable_org(session, org_id, lock=True)
    await limits.check_refund(session, actor, org_id, amount_micros, route.value)
    current = await ledger_store.balances(session, org.id, lock=True)
    if current.paid_micros < amount_micros:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "refundable paid balance is short")
    if route is RefundRoute.ORIGINAL:
        if payment_order_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "payment_order_id required")
        order = await session.get(
            PaymentOrder, payment_order_id, with_for_update=True, populate_existing=True
        )
        if (
            order is None
            or order.customer_org_id != org_id
            or order.status != OrderStatus.CREDITED.value
            or Channel(order.channel) not in ONLINE
        ):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "credited online payment not found")
        requested = await session.scalar(
            select(func.coalesce(func.sum(RefundOrder.amount_micros), 0)).where(
                RefundOrder.payment_order_id == order.id,
                RefundOrder.status == RefundStatus.REQUESTED.value,
            )
        )
        _check_refund_limit(order, int(requested or 0) + amount_micros)
    elif not bank_account:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bank_account required")
    refund_id = uuid.uuid4()
    posted = await ledger.post(
        session,
        refund_freeze(org_id, amount_micros),
        kind=LedgerTxnKind.REFUND,
        idempotency_key=f"refund-freeze:{refund_id}",
        actor=actor.subject,
        customer_org_id=org_id,
        memo=f"refund {refund_id} requested",
    )
    refund = RefundOrder(
        id=refund_id,
        customer_org_id=org_id,
        amount_micros=amount_micros,
        route=route.value,
        payment_order_id=payment_order_id if route is RefundRoute.ORIGINAL else None,
        bank_account=bank_account if route is RefundRoute.BANK_TRANSFER else None,
        reason=reason,
        status=RefundStatus.REQUESTED.value,
        requested_by=actor.subject,
        freeze_txn_id=posted.txn_id,
    )
    session.add(refund)
    await session.flush()
    await audit.append(
        session, actor, "refund.request", "refund_order", str(refund.id), after=refund_state(refund)
    )
    return refund


async def lock_refund(session: AsyncSession, refund_id: uuid.UUID) -> RefundOrder:
    refund = await session.get(RefundOrder, refund_id, with_for_update=True, populate_existing=True)
    if refund is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "refund order not found")
    return refund


async def approve_refund(
    session: AsyncSession, actor: audit.Actor, refund: RefundOrder, approval_id: uuid.UUID
) -> None:
    """批准：记退款流出（退款中 → 待清算），原路退款同时占用支付单的可退金额。"""
    if refund.status != RefundStatus.REQUESTED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, f"refund is {refund.status}")
    current = await ledger_store.balances(session, refund.customer_org_id, lock=True)
    if current.paid_micros < 0:
        # 申请后又透支了实付余额（预扣副本尚未同步时的消费）：先驳回，避免退出未结清的钱
        raise HTTPException(status.HTTP_409_CONFLICT, "paid balance is negative; reject it")
    clearing = Account.CLEARING_BANK_TRANSFER
    if refund.route == RefundRoute.ORIGINAL.value:
        assert refund.payment_order_id is not None
        order = await session.get(
            PaymentOrder, refund.payment_order_id, with_for_update=True, populate_existing=True
        )
        assert order is not None
        _check_refund_limit(order, refund.amount_micros)
        order.refunded_micros += refund.amount_micros
        clearing = CLEARING[Channel(order.channel)]
    posted = await ledger.post(
        session,
        refund_payout(refund.customer_org_id, refund.amount_micros, clearing),
        kind=LedgerTxnKind.REFUND,
        idempotency_key=f"refund-payout:{refund.id}",
        actor=actor.subject,
        customer_org_id=refund.customer_org_id,
        approval_id=approval_id,
        memo=f"refund {refund.id} approved",
    )
    refund.status = RefundStatus.APPROVED.value
    refund.settle_txn_id = posted.txn_id
    refund.approval_id = approval_id
    refund.decided_at = datetime.now(UTC)
    await session.flush()


async def reject_refund(
    session: AsyncSession, actor: audit.Actor, refund_id: uuid.UUID, note: str
) -> RefundOrder:
    refund = await lock_refund(session, refund_id)
    if refund.status != RefundStatus.REQUESTED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, f"refund is {refund.status}")
    if await _pending_approval(session, "refund_order", str(refund.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "an approval is pending for this refund")
    before = refund_state(refund)
    posted = await ledger.post(
        session,
        refund_release(refund.customer_org_id, refund.amount_micros),
        kind=LedgerTxnKind.REFUND,
        idempotency_key=f"refund-release:{refund.id}",
        actor=actor.subject,
        customer_org_id=refund.customer_org_id,
        memo=f"refund {refund.id} rejected",
    )
    refund.status = RefundStatus.REJECTED.value
    refund.settle_txn_id = posted.txn_id
    refund.note = note
    refund.decided_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "refund.reject",
        "refund_order",
        str(refund.id),
        before=before,
        after=refund_state(refund),
        note=note,
    )
    return refund


async def approved_bank_refund(session: AsyncSession, refund_id: uuid.UUID) -> RefundOrder:
    refund = await lock_refund(session, refund_id)
    if (
        refund.status != RefundStatus.APPROVED.value
        or refund.route != RefundRoute.BANK_TRANSFER.value
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "approved bank refund required")
    return refund


async def complete_bank_refund(
    session: AsyncSession, actor: audit.Actor, refund_id: uuid.UUID, reference: str
) -> RefundOrder:
    """财务完成对公转账退款后登记银行流水号。"""
    refund = await approved_bank_refund(session, refund_id)
    before = refund_state(refund)
    refund.status = RefundStatus.REFUNDED.value
    refund.provider_refund_no = reference
    refund.completed_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "refund.complete",
        "refund_order",
        str(refund.id),
        before=before,
        after=refund_state(refund),
        note=reference,
    )
    return refund


@dataclass(slots=True)
class RefundRun:
    refunded: int = 0
    pending: int = 0
    failed: int = 0


async def execute_refunds(
    sessionmaker: async_sessionmaker[AsyncSession],
    gateways: Mapping[Channel, PaymentGateway],
    *,
    limit: int = 100,
    now: datetime | None = None,
    sandbox_only: bool = False,
) -> RefundRun:
    """按首次批准或重试到期时间轮转，渠道以退款单 id 为幂等号。"""
    now = now or datetime.now(UTC)
    actor = audit.Actor(subject="system:refund", realm="system")
    run = RefundRun()
    # 先在短事务内领取批次。网络失败、进程中断或渠道未启用时也会让出队首。
    async with sessionmaker() as session, session.begin():
        rows = (
            await session.execute(
                select(RefundOrder, PaymentOrder)
                .join(PaymentOrder, PaymentOrder.id == RefundOrder.payment_order_id)
                .where(
                    RefundOrder.status == RefundStatus.APPROVED.value,
                    *([PaymentOrder.channel == Channel.SANDBOX.value] if sandbox_only else []),
                    RefundOrder.route == RefundRoute.ORIGINAL.value,
                    or_(RefundOrder.next_attempt_at.is_(None), RefundOrder.next_attempt_at <= now),
                )
                .order_by(
                    func.coalesce(RefundOrder.next_attempt_at, RefundOrder.decided_at),
                    RefundOrder.id,
                )
                .with_for_update(of=RefundOrder, skip_locked=True)
                .limit(limit)
            )
        ).all()
        for refund, _ in rows:
            refund.last_attempted_at = now
            refund.next_attempt_at = now + timedelta(minutes=2)
    for refund, order in rows:
        if refund.decided_at and refund.decided_at <= now - timedelta(days=1):
            logger.warning("refund %s still pending 24h after approval", refund.id)
        gateway = gateways.get(Channel(order.channel))
        if gateway is None:
            logger.error("refund %s has no enabled gateway for %s", refund.id, order.channel)
            run.failed += 1
            continue
        try:
            if isinstance(gateway, SandboxGateway):
                gateway = gateway.bound(sessionmaker)
            outcome = await gateway.refund(
                order.out_trade_no,
                refund.id.hex,
                refund.amount_micros,
                _received(order),
            )
        except PaymentChannelError as exc:
            logger.error("refund %s failed: %s", refund.id, exc)
            run.failed += 1
            continue
        if not outcome.done:
            run.pending += 1
            continue
        async with sessionmaker() as session, session.begin():
            locked = await lock_refund(session, refund.id)
            if locked.status != RefundStatus.APPROVED.value:
                continue
            before = refund_state(locked)
            locked.status = RefundStatus.REFUNDED.value
            locked.provider_refund_no = outcome.provider_refund_no
            locked.completed_at = datetime.now(UTC)
            locked.next_attempt_at = None
            await audit.append(
                session,
                actor,
                "refund.complete",
                "refund_order",
                str(locked.id),
                before=before,
                after=refund_state(locked),
            )
        run.refunded += 1
    return run


# ---- 三方对账：渠道账单 / 支付单 / 账本 ----


@dataclass(slots=True)
class Reconciliation:
    day: date
    checked: int = 0
    differences: list[dict[str, Any]] = field(default_factory=list)
    skipped_channels: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.differences


def _window(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=BILLING_TZ)
    return start, start + timedelta(days=1)


async def _clearing_amount(
    session: AsyncSession, txn_id: uuid.UUID, account: Account, key: str
) -> int:
    amount = await session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount_micros), 0))
        .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
        .join(LedgerTxn, LedgerTxn.id == LedgerEntry.txn_id)
        .where(
            LedgerEntry.txn_id == txn_id,
            LedgerAccount.code == account.value,
            LedgerTxn.idempotency_key == key,
        )
    )
    return int(amount or 0)


async def reconcile(
    sessionmaker: async_sessionmaker[AsyncSession],
    gateways: Mapping[Channel, PaymentGateway],
    day: date,
) -> Reconciliation:
    """按北京时间自然日核对：渠道账单的每一笔都对应一张已入账、金额相同的支付单，账本的
    待清算分录与支付单金额一致；当日入账的支付单都在渠道账单里（前一日账单兜底跨零点的单）。
    退款同理。只报告，不修正。"""
    report = Reconciliation(day)
    start, end = _window(day)
    for channel in (Channel.ALIPAY, Channel.WECHAT, Channel.SANDBOX):
        if channel == Channel.SANDBOX and not isinstance(gateways.get(channel), SandboxGateway):
            continue
        gateway = gateways.get(channel)
        if gateway is None:
            report.skipped_channels.append(channel.value)
            continue
        try:
            if isinstance(gateway, SandboxGateway):
                gateway = gateway.bound(sessionmaker)
            rows = await gateway.bill(day)
        except PaymentChannelError as exc:
            report.differences.append(
                {"channel": channel.value, "kind": "bill_unavailable", "detail": str(exc)}
            )
            continue
        await _reconcile_channel(sessionmaker, gateway, channel, rows, start, end, report)
    return report


async def _reconcile_channel(
    sessionmaker: async_sessionmaker[AsyncSession],
    gateway: PaymentGateway,
    channel: Channel,
    rows: list[BillRow],
    start: datetime,
    end: datetime,
    report: Reconciliation,
) -> None:
    def diff(kind: str, ref: str, **detail: Any) -> None:
        report.differences.append({"channel": channel.value, "kind": kind, "ref": ref, **detail})

    payments = {r.out_trade_no: r for r in rows if r.kind is BillKind.PAYMENT}
    refunds: dict[str, BillRow] = {}
    refund_ids: list[uuid.UUID] = []
    for row in rows:
        if row.kind is not BillKind.REFUND:
            continue
        report.checked += 1
        if not row.refund_no:
            diff("refund_missing_number", row.out_trade_no)
            continue
        if row.refund_no in refunds:
            diff("refund_duplicate", row.refund_no)
            continue
        try:
            refund_ids.append(uuid.UUID(row.refund_no))
        except ValueError:
            diff("refund_bill_only", row.refund_no, amount_micros=row.amount_micros)
            continue
        refunds[row.refund_no] = row
    clearing = CLEARING[channel]
    async with sessionmaker() as session:
        by_no = {
            o.out_trade_no: o
            for o in await session.scalars(
                select(PaymentOrder).where(PaymentOrder.out_trade_no.in_(list(payments)))
            )
        }
        for no, row in payments.items():
            report.checked += 1
            order = by_no.get(no)
            if order is None or order.channel != channel.value:
                diff("bill_only", no, amount_micros=row.amount_micros)
            elif order.status != OrderStatus.CREDITED.value:
                diff("not_credited", no, status=order.status, amount_micros=row.amount_micros)
            elif order.paid_amount_micros != row.amount_micros:
                diff("amount_mismatch", no, bill=row.amount_micros, order=order.paid_amount_micros)
            elif order.ledger_txn_id is None or (
                await _clearing_amount(session, order.ledger_txn_id, clearing, f"pay:{no}")
                != row.amount_micros
            ):
                diff("ledger_mismatch", no)
        credited = list(
            await session.scalars(
                select(PaymentOrder).where(
                    PaymentOrder.channel == channel.value,
                    PaymentOrder.status == OrderStatus.CREDITED.value,
                    PaymentOrder.paid_at >= start,
                    PaymentOrder.paid_at < end,
                )
            )
        )
        missing = [o for o in credited if o.out_trade_no not in payments]
        # 按完成日反查本地单。正向只额外取账单中点名的退款，允许跨零点才确认成功。
        pairs = await session.execute(
            select(RefundOrder, PaymentOrder)
            .join(PaymentOrder, PaymentOrder.id == RefundOrder.payment_order_id)
            .where(
                PaymentOrder.channel == channel.value,
                RefundOrder.route == RefundRoute.ORIGINAL.value,
                RefundOrder.status.in_([RefundStatus.APPROVED.value, RefundStatus.REFUNDED.value]),
                or_(
                    RefundOrder.id.in_(refund_ids),
                    and_(RefundOrder.completed_at >= start, RefundOrder.completed_at < end),
                ),
            )
        )
        local = {refund.id.hex: (refund, payment) for refund, payment in pairs}
        missing_refunds = {
            no
            for no, (refund, _) in local.items()
            if no not in refunds and refund.status == RefundStatus.REFUNDED.value
        }
        if missing or missing_refunds:
            try:
                earlier = await gateway.bill((start - timedelta(days=1)).date())
            except PaymentChannelError as exc:
                diff(
                    "bill_unavailable",
                    (start - timedelta(days=1)).date().isoformat(),
                    detail=str(exc),
                )
                earlier = []
            seen = {r.out_trade_no for r in earlier if r.kind is BillKind.PAYMENT}
            for order in missing:
                if order.out_trade_no not in seen:
                    diff("order_only", order.out_trade_no, amount_micros=order.paid_amount_micros)
            # 前一日的退款也要核对原单、实退金额和清算分录，不能只看退款号。
            for row in earlier:
                if (
                    row.kind is BillKind.REFUND
                    and row.refund_no
                    and row.refund_no in missing_refunds
                ):
                    if row.refund_no in refunds:
                        diff("refund_duplicate", row.refund_no)
                    refunds[row.refund_no] = row
            for no in sorted(missing_refunds - refunds.keys()):
                diff("refund_order_only", no, amount_micros=local[no][0].amount_micros)

        for refund_no, row in refunds.items():
            pair = local.get(refund_no)
            if pair is None:
                diff("refund_bill_only", refund_no, amount_micros=row.amount_micros)
                continue
            refund, payment = pair
            if (
                payment.status != OrderStatus.CREDITED.value
                or payment.customer_org_id != refund.customer_org_id
                or payment.out_trade_no != row.out_trade_no
                or payment.provider_trade_no != row.provider_trade_no
            ):
                diff(
                    "refund_payment_mismatch",
                    refund_no,
                    bill=row.out_trade_no,
                    order=payment.out_trade_no,
                )
            if refund.amount_micros != row.amount_micros:
                diff(
                    "refund_amount_mismatch",
                    refund_no,
                    bill=row.amount_micros,
                    refund=refund.amount_micros,
                )
            if refund.status != RefundStatus.REFUNDED.value:
                diff("refund_not_completed", refund_no)
            elif not refund.completed_at or not start <= refund.completed_at < end + timedelta(
                days=1
            ):
                diff("refund_date_mismatch", refund_no)
            if refund.settle_txn_id is None or (
                await _clearing_amount(
                    session, refund.settle_txn_id, clearing, f"refund-payout:{refund.id}"
                )
                != -refund.amount_micros
            ):
                diff("refund_ledger_mismatch", refund_no)
