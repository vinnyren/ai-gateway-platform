"""资金相关的审批类型：对公转账（及挂起单）入账、退款。发起与复核都是财务（另一人），平台超管可复核。"""

import uuid
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.payments import Channel, OrderStatus, check_amount
from portal_api import audit, bank_reference
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.models import Approval, PaymentOrder, RefundOrder
from portal_api.payments import service


def _uuid(target_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(target_id)
    except ValueError as exc:
        raise ApprovalError(422, "target must be a UUID") from exc


async def _noop(session: AsyncSession, litellm: LiteLLMAdmin, target_id: str) -> None:
    """余额变化由 portal_worker 的 resync 带到网关。"""


def _checker(approval: Approval) -> audit.Actor:
    assert approval.checker is not None
    return audit.Actor(subject=approval.checker, realm="staff")


# ---- 对公转账 / 挂起单入账 ----


class PaymentCredit(BaseModel):
    received_micros: int = Field(gt=0)
    bank_reference: str = Field(min_length=1, max_length=128)  # 银行流水号或渠道交易号


async def _order_snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    order = await session.get(PaymentOrder, _uuid(target_id))
    if order is None:
        raise ApprovalError(404, "payment order not found")
    if order.status not in (OrderStatus.SUBMITTED.value, OrderStatus.SUSPENDED.value):
        raise ApprovalError(409, f"payment order is {order.status}")
    return service.order_state(order)


async def _credit(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, PaymentCredit)
    try:
        check_amount(payload.received_micros)
    except ValueError as exc:
        raise ApprovalError(422, str(exc)) from exc
    order = await session.get(
        PaymentOrder, _uuid(approval.target_id), with_for_update=True, populate_existing=True
    )
    if order is None:
        raise ApprovalError(404, "payment order not found")
    before = service.order_state(order)
    reference = (
        payload.bank_reference
        if order.status == OrderStatus.SUBMITTED.value
        else order.provider_trade_no or payload.bank_reference
    )
    if reference:
        if order.channel == Channel.BANK_TRANSFER.value:
            # 与账单核销共用流水号锁（bank_reference 模块）：一笔到账只能入账一次
            available = await bank_reference.claim(session, reference, except_order=order.id)
        else:
            available = (
                await session.scalar(
                    select(PaymentOrder.id).where(
                        PaymentOrder.channel == order.channel,
                        PaymentOrder.provider_trade_no == reference,
                        PaymentOrder.id != order.id,
                    )
                )
            ) is None
        if not available:
            raise ApprovalError(409, "this bank reference is already credited to another order")
    try:
        await service.credit(
            session,
            _checker(approval),
            order,
            provider_trade_no=reference,
            amount_micros=payload.received_micros,
            approval_id=approval.id,
        )
    except HTTPException as exc:
        raise ApprovalError(exc.status_code, str(exc.detail)) from exc
    return before, service.order_state(order)


PAYMENT_CREDIT = register(
    ApprovalKind(
        type="payment_credit",
        target_type="payment_order",
        payload_model=PaymentCredit,
        submit_permission=("payment", "credit_request"),
        decide_permission=("payment", "credit_approve"),
        snapshot=_order_snapshot,
        apply=_credit,
        project=_noop,
        department_of=lambda _target: None,
    )
)


# ---- 退款 ----


class RefundApprove(BaseModel):
    note: str = Field(default="", max_length=2000)


async def _refund_snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    refund = await session.get(RefundOrder, _uuid(target_id))
    if refund is None:
        raise ApprovalError(404, "refund order not found")
    if refund.status != "requested":
        raise ApprovalError(409, f"refund is {refund.status}")
    snapshot = service.refund_state(refund)
    if refund.bank_account:
        account = refund.bank_account
        number = account["account_no"]
        snapshot["masked_bank_account"] = {
            "account_name": account["account_name"][:1] + "***",
            "account_no": "****" + number[-4 if len(number) > 4 else -2 :],
            "bank_name": account["bank_name"],
        }
    return snapshot


async def _approve_refund(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        refund = await service.lock_refund(session, _uuid(approval.target_id))
        before = service.refund_state(refund)
        await service.approve_refund(session, _checker(approval), refund, approval.id)
    except HTTPException as exc:
        raise ApprovalError(exc.status_code, str(exc.detail)) from exc
    return before, service.refund_state(refund)


REFUND_APPROVE = register(
    ApprovalKind(
        type="refund_approve",
        target_type="refund_order",
        payload_model=RefundApprove,
        submit_permission=("refund", "request"),
        decide_permission=("refund", "approve"),
        snapshot=_refund_snapshot,
        apply=_approve_refund,
        project=_noop,
        department_of=lambda _target: None,
    )
)
