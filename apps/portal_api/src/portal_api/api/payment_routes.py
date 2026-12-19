"""资金入口 API（方案 5.8、7.3）：线上支付、渠道回调、对公转账、兑换码、退款。

入账、退款等动作走通用审批（/api/v1/approvals/{id}/approve）；渠道回调不需要登录，靠验签。
"""

import base64
import binascii
import csv
import io
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select

from gw_contracts.content_archive import ObjectStore
from gw_domain.payments import Channel, OrderStatus, RefundRoute
from portal_api import approvals, audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import (
    ApprovalOut,
    BankTransferIn,
    CheckoutOut,
    NoteIn,
    OrgPaymentLimitsOut,
    PaymentCreditIn,
    PaymentLimitsIn,
    PaymentLimitsOut,
    PaymentOrderIn,
    PaymentOrderOut,
    ReasonIn,
    RedeemBatchOut,
    RedeemBatchRequestIn,
    RedeemIn,
    RedemptionOut,
    ReferenceIn,
    RefundBankAccountOut,
    RefundOut,
    RefundRequestIn,
    SandboxPayIn,
)
from portal_api.customer import load_org
from portal_api.models import Approval, PaymentOrder, RedeemBatch, RefundOrder
from portal_api.payments import limits, redeem, service
from portal_api.payments.approvals import PAYMENT_CREDIT, REFUND_APPROVE
from portal_api.payments.base import NoticeError, PaymentChannelError, PaymentGateway
from portal_api.payments.redeem import REDEEM_BATCH_CREATE
from portal_api.payments.sandbox import SandboxGateway
from portal_api.payments.vouchers import submit_transfer

logger = logging.getLogger("portal_api.payments")
router = APIRouter(prefix="/api/v1")


def get_gateways(request: Request) -> dict[Channel, PaymentGateway]:
    gateways: dict[Channel, PaymentGateway] = request.app.state.payment_gateways
    return gateways


def get_vouchers(request: Request) -> ObjectStore | None:
    store: ObjectStore | None = request.app.state.vouchers
    return store


GatewaysDep = Annotated[dict[Channel, PaymentGateway], Depends(get_gateways)]
VouchersDep = Annotated[ObjectStore | None, Depends(get_vouchers)]


async def _submit(
    session: SessionDep,
    actor: ActorDep,
    kind: approvals.ApprovalKind,
    target_id: str,
    raw: dict[str, object],
    reason: str,
) -> Approval:
    try:
        payload = approvals.parse_payload(kind, raw)
        approval = await approvals.submit(session, actor, kind, target_id, payload, reason)
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()
    return approval


# ---- 客户：线上支付 ----


@router.post(
    "/customer-orgs/{org_id}/payment-orders",
    response_model=CheckoutOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_payment(
    org_id: uuid.UUID,
    body: PaymentOrderIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    gateways: GatewaysDep,
) -> CheckoutOut:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "payment", "create_own")
    channel = Channel(body.channel)
    gateway = gateways.get(channel)
    if gateway is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"payment channel {channel} is not enabled")
    order = await service.new_order(session, actor, org_id, channel, body.amount_micros)
    await session.commit()
    try:
        checkout = await gateway.create(order.out_trade_no, order.amount_micros, "API 余额充值")
    except PaymentChannelError as exc:
        logger.error("create order %s failed: %s", order.out_trade_no, exc)
        failed = await session.get(PaymentOrder, order.id, with_for_update=True)
        assert failed is not None
        failed.status = OrderStatus.CLOSED.value
        await session.commit()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "payment channel unavailable") from exc
    return CheckoutOut(
        order=PaymentOrderOut.model_validate(order),
        code_url=checkout.code_url,
        pay_url=checkout.pay_url,
    )


@router.post("/payments/{channel}/notify", include_in_schema=False)
async def payment_notify(
    channel: str, request: Request, session: SessionDep, gateways: GatewaysDep
) -> Response:
    """渠道异步通知：验签 → 金额校验 → 入账。验签失败 400（渠道会重发）；其余都应答成功。"""
    try:
        gateway = gateways[Channel(channel)]
    except (ValueError, KeyError) as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown payment channel") from exc
    body = await request.body()
    try:
        notice = gateway.parse_notice(dict(request.headers), body)
    except NoticeError as exc:
        logger.warning("rejected %s notice: %s", channel, exc)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid notice") from exc
    actor = audit.Actor(subject=f"system:{channel}-notify", realm="system")
    outcome = await service.apply_notice(session, actor, gateway.channel, notice)
    await session.commit()
    logger.info("%s notice %s: %s", channel, notice.out_trade_no, outcome)
    ack = gateway.ack()
    return Response(ack.body, status_code=ack.status_code, media_type=ack.media_type)


@router.post("/payments/sandbox/orders/{out_trade_no}/pay", response_model=PaymentOrderOut)
async def sandbox_pay(
    out_trade_no: str,
    body: SandboxPayIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    gateways: GatewaysDep,
) -> PaymentOrder:
    """模拟渠道付款：构造签名回调并走真实的回调处理（仅非生产环境、启用了模拟渠道时）。"""
    gateway = gateways.get(Channel.SANDBOX)
    if not isinstance(gateway, SandboxGateway):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sandbox channel is not enabled")
    order = await session.scalar(
        select(PaymentOrder).where(PaymentOrder.out_trade_no == out_trade_no)
    )
    if order is None or order.channel != Channel.SANDBOX.value:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sandbox order not found")
    await require_org(request, session, principal, order.customer_org_id, "payment", "create_own")
    headers, raw = gateway.signed_notice(out_trade_no, body.amount_micros or order.amount_micros)
    notice = gateway.parse_notice(headers, raw)
    actor = audit.Actor(subject="system:sandbox-notify", realm="system")
    await service.apply_notice(session, actor, Channel.SANDBOX, notice)
    await session.commit()
    await session.refresh(order)
    return order


# ---- 客户：对公转账 ----


@router.post(
    "/customer-orgs/{org_id}/bank-transfers",
    response_model=PaymentOrderOut,
    status_code=status.HTTP_201_CREATED,
)
async def submit_bank_transfer(
    org_id: uuid.UUID,
    body: BankTransferIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    vouchers: VouchersDep,
) -> PaymentOrder:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "payment", "create_own")
    if vouchers is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "voucher storage is not configured")
    try:
        data = base64.b64decode(body.voucher.data_base64, validate=True)
    except binascii.Error as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "voucher is not base64") from exc
    if not data or len(data) > request.app.state.settings.voucher_max_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "voucher is empty or too large")
    return await submit_transfer(
        session, actor, org_id, body.amount_micros, body.payer_note, vouchers, data
    )


@router.get("/customer-orgs/{org_id}/payment-orders", response_model=list[PaymentOrderOut])
async def list_org_payments(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[PaymentOrder]:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "ledger", "read")
    return list(
        await session.scalars(
            select(PaymentOrder)
            .where(PaymentOrder.customer_org_id == org_id)
            .order_by(PaymentOrder.created_at.desc())
            .limit(200)
        )
    )


# ---- 财务：支付单 ----


@router.get("/payment-orders", response_model=list[PaymentOrderOut])
async def list_payments(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> list[PaymentOrder]:
    await require(request, session, principal, None, "payment", "read")
    query = select(PaymentOrder).order_by(PaymentOrder.created_at.desc()).limit(500)
    wanted = request.query_params.get("status")
    if wanted:
        query = query.where(PaymentOrder.status == wanted)
    return list(await session.scalars(query))


@router.get("/payment-orders/{order_id}/voucher")
async def get_voucher(
    order_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    vouchers: VouchersDep,
) -> Response:
    await require(request, session, principal, None, "payment", "read")
    order = await session.get(PaymentOrder, order_id)
    if order is None or order.voucher_key is None or vouchers is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "voucher not found")
    data = await vouchers.get(order.voucher_key)
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "voucher object missing")
    await audit.append(session, actor, "payment.voucher_read", "payment_order", str(order.id))
    await session.commit()
    return Response(data, media_type="application/octet-stream")


@router.post(
    "/payment-orders/{order_id}/credit-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_credit(
    order_id: uuid.UUID,
    body: PaymentCreditIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *PAYMENT_CREDIT.submit_permission)
    return await _submit(
        session,
        actor,
        PAYMENT_CREDIT,
        str(order_id),
        {"received_micros": body.received_micros, "bank_reference": body.bank_reference},
        body.reason,
    )


@router.post("/payment-orders/{order_id}/reject", response_model=PaymentOrderOut)
async def reject_payment(
    order_id: uuid.UUID,
    body: NoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> PaymentOrder:
    await require(request, session, principal, None, "payment", "reject")
    order = await service.reject_order(session, actor, order_id, body.note)
    await session.commit()
    return order


# ---- 兑换码 ----


@router.post(
    "/redeem-batches/requests", response_model=ApprovalOut, status_code=status.HTTP_201_CREATED
)
async def request_redeem_batch(
    body: RedeemBatchRequestIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *REDEEM_BATCH_CREATE.submit_permission)
    raw = body.model_dump(mode="json", exclude={"reason"})
    return await _submit(session, actor, REDEEM_BATCH_CREATE, str(uuid.uuid4()), raw, body.reason)


@router.get("/redeem-batches", response_model=list[RedeemBatchOut])
async def list_redeem_batches(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[RedeemBatch]:
    await require(request, session, principal, None, "redeem", "read")
    return list(await session.scalars(select(RedeemBatch).order_by(RedeemBatch.created_at.desc())))


@router.post("/redeem-batches/{batch_id}/export")
async def export_redeem_batch(
    batch_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Response:
    """整批明文码只导出这一次（CSV）；之后库里只剩哈希。"""
    await require(request, session, principal, None, "redeem", "export")
    batch, codes = await redeem.export_codes(session, actor, batch_id)
    await session.commit()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["code", "fund_nature", "face_value_micros", "expires_at"])
    for code in codes:
        writer.writerow([code, batch.fund_nature, batch.face_value_micros, batch.expires_at])
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="redeem-{batch.id}.csv"'},
    )


@router.post("/customer-orgs/{org_id}/redemptions", response_model=RedemptionOut)
async def redeem_code(
    org_id: uuid.UUID,
    body: RedeemIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> RedemptionOut:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "redeem", "use")
    _, batch = await redeem.redeem(session, actor, org_id, body.code)
    await session.commit()
    return RedemptionOut(fund_nature=batch.fund_nature, amount_micros=batch.face_value_micros)


# ---- 退款 ----


@router.post(
    "/customer-orgs/{org_id}/refund-requests",
    response_model=RefundOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_refund(
    org_id: uuid.UUID,
    body: RefundRequestIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> RefundOrder:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "refund", "request_own")
    refund = await service.request_refund(
        session,
        actor,
        org_id,
        body.amount_micros,
        RefundRoute(body.route),
        body.reason,
        payment_order_id=body.payment_order_id,
        bank_account=body.bank_account.model_dump() if body.bank_account else None,
    )
    await session.commit()
    return refund


@router.get("/customer-orgs/{org_id}/refund-orders", response_model=list[RefundOut])
async def list_org_refunds(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[RefundOrder]:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "ledger", "read")
    return list(
        await session.scalars(
            select(RefundOrder)
            .where(RefundOrder.customer_org_id == org_id)
            .order_by(RefundOrder.created_at.desc())
        )
    )


@router.get("/refund-orders", response_model=list[RefundOut])
async def list_refunds(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[RefundOrder]:
    await require(request, session, principal, None, "refund", "read")
    query = select(RefundOrder).order_by(RefundOrder.created_at.desc()).limit(500)
    wanted = request.query_params.get("status")
    if wanted:
        query = query.where(RefundOrder.status == wanted)
    return list(await session.scalars(query))


@router.post(
    "/refund-orders/{refund_id}/approval-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_refund_approval(
    refund_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *REFUND_APPROVE.submit_permission)
    return await _submit(session, actor, REFUND_APPROVE, str(refund_id), {}, body.reason)


@router.post("/refund-orders/{refund_id}/reject", response_model=RefundOut)
async def reject_refund(
    refund_id: uuid.UUID,
    body: NoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> RefundOrder:
    await require(request, session, principal, None, "refund", "reject")
    refund = await service.reject_refund(session, actor, refund_id, body.note)
    await session.commit()
    return refund


@router.get("/refund-orders/{refund_id}/bank-account", response_model=RefundBankAccountOut)
async def get_refund_bank_account(
    refund_id: uuid.UUID,
    request: Request,
    response: Response,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> RefundBankAccountOut:
    """仅允许打款人核对已批准、尚未付出的对公退款，访问入审计，响应不缓存。"""
    await require(request, session, principal, None, "refund", "complete")
    refund = await service.approved_bank_refund(session, refund_id)
    if not refund.bank_account:
        raise HTTPException(status.HTTP_409_CONFLICT, "missing refund bank account")
    account = RefundBankAccountOut.model_validate(refund.bank_account)
    await audit.append(session, actor, "refund.bank_account_read", "refund_order", str(refund.id))
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return account


@router.post("/refund-orders/{refund_id}/complete", response_model=RefundOut)
async def complete_refund(
    refund_id: uuid.UUID,
    body: ReferenceIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> RefundOrder:
    await require(request, session, principal, None, "refund", "complete")
    refund = await service.complete_bank_refund(session, actor, refund_id, body.bank_reference)
    await session.commit()
    return refund


# ---- 单日充值与退款上限 ----


@router.get("/billing-settings/payment-limits", response_model=PaymentLimitsOut)
async def get_payment_limits(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> PaymentLimitsOut:
    await require(request, session, principal, None, "payment", "read")
    return PaymentLimitsOut(
        topup_daily_micros=await limits.topup_limit(session),
        refund_daily_micros=await limits.refund_limit(session),
    )


@router.put("/billing-settings/payment-limits", response_model=PaymentLimitsOut)
async def put_payment_limits(
    body: PaymentLimitsIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> PaymentLimitsOut:
    await require(request, session, principal, None, "payment", "configure")
    topup, refund = await limits.set_limits(
        session, actor, body.topup_daily_micros, body.refund_daily_micros, body.note
    )
    await session.commit()
    return PaymentLimitsOut(topup_daily_micros=topup, refund_daily_micros=refund)


@router.get("/customer-orgs/{org_id}/payment-limits", response_model=OrgPaymentLimitsOut)
async def get_org_payment_limits(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> OrgPaymentLimitsOut:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "ledger", "read")
    return OrgPaymentLimitsOut(
        topup_daily_micros=await limits.topup_limit(session),
        refund_daily_micros=await limits.refund_limit(session),
        topup_used_micros=await limits.topped_up_today(session, org_id),
        refund_used_micros=await limits.refunded_today(session, org_id),
    )
