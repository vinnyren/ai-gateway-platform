"""资金流程跨事务边界的 PostgreSQL 回归，渠道和回单存储均为测试替身。"""

import uuid
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_payments_api import (
    FakeChannel,
    MemoryVouchers,
    _approve,
    _balance,
    _org,
    _sandbox_paid,
)
from test_payments_api import pay as pay
from test_payments_api import payment_channels as payment_channels

from gw_domain.payments import Channel
from gw_domain.plans import BILLING_TZ
from portal_api import audit
from portal_api.models import AuditLog, PaymentOrder, PendingVoucher, RefundOrder
from portal_api.payments import service, vouchers
from portal_api.payments.base import BillKind, BillRow, Notice, PaymentChannelError, RefundOutcome

YUAN = 1_000_000
Sessions = async_sessionmaker[AsyncSession]


class VoucherStore(MemoryVouchers):
    fail_delete = False

    async def delete(self, keys: Iterable[str]) -> int:
        if self.fail_delete:
            raise OSError("store unavailable")
        count = 0
        for key in keys:
            count += self.objects.pop(key, None) is not None
        return count


@pytest.fixture
def payment_vouchers() -> VoucherStore:
    return VoucherStore()


async def _refund(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    org: str,
    order: dict[str, Any],
    yuan: int,
    *,
    expected: int = 201,
) -> httpx.Response:
    response = await pay.post(
        f"/api/v1/customer-orgs/{org}/refund-requests",
        headers=idp.customer_headers("customer"),
        json={
            "route": "original",
            "payment_order_id": order["id"],
            "reason": "退款",
            "amount_micros": yuan * YUAN,
        },
    )
    assert response.status_code == expected, response.text
    return response


async def _submit(pay: httpx.AsyncClient, idp: FakeIdP, refund_id: str) -> httpx.Response:
    return await pay.post(
        f"/api/v1/refund-orders/{refund_id}/approval-requests",
        headers=idp.headers("maker", ["finance"]),
        json={"reason": "核实"},
    )


async def _approved_refund(
    pay: httpx.AsyncClient, idp: FakeIdP, org: str, order: dict[str, Any], yuan: int
) -> uuid.UUID:
    refund_id = (await _refund(pay, idp, org, order, yuan)).json()["id"]
    request = await _submit(pay, idp, refund_id)
    assert (await _approve(pay, request, idp.headers("checker", ["finance"]))).status_code == 200
    return uuid.UUID(refund_id)


@pytest.mark.parametrize("received", [40, 60])
async def test_refund_limit_is_verified_receipt_not_order_face_value(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    payment_channels: dict[Channel, Any],
    received: int,
) -> None:
    org = await _org(pay, idp, sessionmaker, "customer")
    await _sandbox_paid(pay, idp, org, "customer", 100 * YUAN)
    customer = idp.customer_headers("customer")
    order = (
        await pay.post(
            f"/api/v1/customer-orgs/{org}/payment-orders",
            headers=customer,
            json={"channel": "sandbox", "amount_micros": 50 * YUAN},
        )
    ).json()["order"]
    r = await pay.post(
        f"/api/v1/payments/sandbox/orders/{order['out_trade_no']}/pay",
        headers=customer,
        json={"amount_micros": received * YUAN},
    )
    assert r.json()["status"] == "suspended"
    request = await pay.post(
        f"/api/v1/payment-orders/{order['id']}/credit-requests",
        json={"received_micros": received * YUAN, "bank_reference": "X", "reason": "核实"},
        headers=idp.headers("maker", ["finance"]),
    )
    checker = idp.headers("checker", ["finance"])
    assert (await _approve(pay, request, checker)).status_code == 200
    pending = await _refund(pay, idp, org, order, 10)
    await _refund(pay, idp, org, order, received - 9, expected=409)
    await _approved_refund(pay, idp, org, order, received - 10)
    request = await _submit(pay, idp, pending.json()["id"])
    assert (await _approve(pay, request, checker)).status_code == 200
    await _refund(pay, idp, org, order, 1, expected=409)
    balance = await _balance(pay, idp, org)
    assert (balance["paid_micros"], balance["refunding_micros"]) == (100 * YUAN, 0)

    totals = []

    async def execute(no: str, refund_no: str, amount: int, total: int) -> RefundOutcome:
        totals.append(total)
        return RefundOutcome(True, False, "ok")

    payment_channels[Channel.SANDBOX].refund = execute
    assert (await service.execute_refunds(sessionmaker, payment_channels)).refunded == 2
    assert totals == [received * YUAN, received * YUAN]
    with pytest.raises(IntegrityError, match="payment_order_refund_bounded"):
        async with sessionmaker() as session, session.begin():
            await session.execute(
                update(PaymentOrder)
                .where(PaymentOrder.id == uuid.UUID(order["id"]))
                .values(refunded_micros=(received + 1) * YUAN)
            )


async def test_legacy_null_receipt_and_failed_approval_can_be_released(
    pay: httpx.AsyncClient, idp: FakeIdP, sessionmaker: Sessions
) -> None:
    org = await _org(pay, idp, sessionmaker, "customer")
    order = await _sandbox_paid(pay, idp, org, "customer", 50 * YUAN)

    async def change_receipt(amount: int | None) -> None:
        async with sessionmaker() as session, session.begin():
            await session.execute(
                update(PaymentOrder)
                .where(PaymentOrder.id == uuid.UUID(order["id"]))
                .values(paid_amount_micros=amount)
            )

    await change_receipt(None)
    refund_id = (await _refund(pay, idp, org, order, 50)).json()["id"]
    approval = await _submit(pay, idp, refund_id)
    # 模拟申请后核实的实收额变小，不能批准超额退款。复核驳回后再驳回原申请，解冻一次。
    await change_receipt(40 * YUAN)
    checker = idp.headers("checker", ["finance"])
    assert (await _approve(pay, approval, checker)).status_code == 409
    reject = await pay.post(
        f"/api/v1/approvals/{approval.json()['id']}/reject", headers=checker, json={"note": "差额"}
    )
    assert reject.status_code == 200, reject.text
    for expected in [200, 409]:
        rejected = await pay.post(
            f"/api/v1/refund-orders/{refund_id}/reject", headers=checker, json={"note": "差额"}
        )
        assert rejected.status_code == expected
    balance = await _balance(pay, idp, org)
    assert (balance["paid_micros"], balance["refunding_micros"]) == (50 * YUAN, 0)


async def test_reconciliation_checks_both_directions_date_channel_and_payout(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    payment_channels: dict[Channel, Any],
) -> None:
    org = await _org(pay, idp, sessionmaker, "customer")
    order = (
        await pay.post(
            f"/api/v1/customer-orgs/{org}/payment-orders",
            headers=idp.customer_headers("customer"),
            json={"channel": "alipay", "amount_micros": 50 * YUAN},
        )
    ).json()["order"]
    no = order["out_trade_no"]
    async with sessionmaker() as session, session.begin():
        assert (
            await service.apply_notice(
                session,
                audit.Actor("test", "system"),
                Channel.ALIPAY,
                Notice(no, "PAY", 50 * YUAN, True),
            )
            == "credited"
        )
    first = await _approved_refund(pay, idp, org, order, 10)
    fake: FakeChannel = payment_channels[Channel.ALIPAY]
    today = datetime.now(BILLING_TZ).date()
    yesterday = today - timedelta(days=1)
    payment_row = BillRow(no, "PAY", BillKind.PAYMENT, 50 * YUAN)
    refund_row = BillRow(no, "PAY", BillKind.REFUND, 10 * YUAN, first.hex)

    async def differences(*refund_rows: BillRow) -> list[str]:
        fake.bills[today] = [payment_row, *refund_rows]
        report = await service.reconcile(sessionmaker, payment_channels, today)
        return [d["kind"] for d in report.differences]

    assert await differences() == []  # 仅已批，渠道仍在处理
    assert await differences(refund_row) == ["refund_not_completed"]
    assert (await service.execute_refunds(sessionmaker, payment_channels)).refunded == 1
    assert await differences() == ["refund_order_only"]
    assert await differences(refund_row) == []
    assert await differences(refund_row, replace(refund_row, refund_no="unknown")) == [
        "refund_bill_only"
    ]
    assert await differences(refund_row, refund_row) == ["refund_duplicate"]
    assert await differences(replace(refund_row, out_trade_no="other")) == [
        "refund_payment_mismatch"
    ]
    assert await differences(replace(refund_row, amount_micros=YUAN)) == ["refund_amount_mismatch"]

    # 渠道昨天已退款，本地今天才确认。两天的对账均应核对通过，并校验补查金额。
    fake.bills[yesterday] = [refund_row]
    assert await differences() == []
    assert (await service.reconcile(sessionmaker, payment_channels, yesterday)).ok
    fake.bills[yesterday] = [replace(refund_row, amount_micros=YUAN)]
    assert await differences() == ["refund_amount_mismatch"]
    fake.bills[yesterday] = []

    # 微信账单上的同号不能匹配支付宝的退款，支付宝的本地单仍需单独核对。
    wechat = FakeChannel()
    payment_channels[Channel.WECHAT] = wechat
    wechat.bills[today] = [refund_row]
    assert await differences(refund_row) == ["refund_bill_only"]
    wechat.bills[today] = []
    async with sessionmaker() as session, session.begin():
        refund = await session.get(RefundOrder, first)
        assert refund is not None
        refund.settle_txn_id = refund.freeze_txn_id
    assert await differences(refund_row) == ["refund_ledger_mismatch"]


@pytest.mark.parametrize("failure", ["pending", "error", "missing_gateway"])
async def test_refund_retry_rotates_and_keeps_original_id(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    payment_channels: dict[Channel, Any],
    failure: str,
) -> None:
    org = await _org(pay, idp, sessionmaker, "customer")
    order = await _sandbox_paid(pay, idp, org, "customer", 50 * YUAN)
    first = await _approved_refund(pay, idp, org, order, 10)
    second = await _approved_refund(pay, idp, org, order, 15)
    now = datetime.now(UTC)
    seen = []

    async def attempt(no: str, refund_no: str, amount: int, total: int) -> RefundOutcome:
        seen.append(refund_no)
        if len(seen) == 1 and failure == "error":
            raise PaymentChannelError("offline")
        if len(seen) == 1 and failure == "pending":
            return RefundOutcome(False, True)
        return RefundOutcome(True, False)

    payment_channels[Channel.SANDBOX].refund = attempt
    initial = {} if failure == "missing_gateway" else payment_channels
    run = await service.execute_refunds(sessionmaker, initial, limit=1, now=now)
    assert run.pending + run.failed == 1
    run = await service.execute_refunds(sessionmaker, payment_channels, limit=1, now=now)
    assert run.refunded == 1 and seen[-1] == second.hex
    assert (await service.execute_refunds(sessionmaker, payment_channels, now=now)).refunded == 0
    async with sessionmaker() as session:
        waiting = await session.get(RefundOrder, first)
        assert waiting and waiting.last_attempted_at == now
        assert waiting.next_attempt_at and waiting.next_attempt_at > now
        due = waiting.next_attempt_at
    assert (await service.execute_refunds(sessionmaker, payment_channels, now=due)).refunded == 1
    assert seen[-1] == first.hex


async def test_refund_account_is_approved_finance_only_uncached_and_audited(
    pay: httpx.AsyncClient, idp: FakeIdP, sessionmaker: Sessions
) -> None:
    org = await _org(pay, idp, sessionmaker, "customer")
    order = await _sandbox_paid(pay, idp, org, "customer", 100 * YUAN)
    customer = idp.customer_headers("customer")
    fin = idp.headers("cashier", ["finance"])
    account = {
        "account_name": "测试单位甲",
        "account_no": "6222000011112222",
        "bank_name": "测试银行",
    }
    created = await pay.post(
        f"/api/v1/customer-orgs/{org}/refund-requests",
        headers=customer,
        json={
            "route": "bank_transfer",
            "amount_micros": 20 * YUAN,
            "reason": "转账",
            "bank_account": account,
        },
    )
    assert created.status_code == 201 and "bank_account" not in created.json()
    refund_id = created.json()["id"]
    url = f"/api/v1/refund-orders/{refund_id}/bank-account"
    assert (await pay.get(url, headers=fin)).status_code == 409
    approval = await _submit(pay, idp, refund_id)
    masked = approval.json()["current"]["masked_bank_account"]
    assert masked["account_no"] == "****2222" and masked["account_name"] == "测***"
    assert account["account_no"] not in approval.text
    assert (await _approve(pay, approval, idp.headers("checker", ["finance"]))).status_code == 200

    for who in [customer, idp.headers("admin", ["platform_admin"]), idp.headers("au", ["auditor"])]:
        assert (await pay.get(url, headers=who)).status_code == 403
    for path, headers in [
        ("/api/v1/refund-orders", fin),
        (f"/api/v1/customer-orgs/{org}/refund-orders", customer),
    ]:
        listing = await pay.get(path, headers=headers)
        assert listing.status_code == 200 and account["account_no"] not in listing.text
        assert "bank_account" not in listing.json()[0]
    for _ in range(2):
        detail = await pay.get(url, headers=fin)
        assert detail.status_code == 200 and detail.json() == account
        assert detail.headers["Cache-Control"] == "no-store"
    completed = await pay.post(
        f"/api/v1/refund-orders/{refund_id}/complete",
        headers=fin,
        json={"bank_reference": "BANK-01"},
    )
    assert completed.status_code == 200 and account["account_no"] not in completed.text
    assert (await pay.get(url, headers=fin)).status_code == 409
    original = await _approved_refund(pay, idp, org, order, 10)
    assert (
        await pay.get(f"/api/v1/refund-orders/{original}/bank-account", headers=fin)
    ).status_code == 409
    async with sessionmaker() as session:
        records = list(await session.scalars(select(AuditLog)))
        reads = [r for r in records if r.action == "refund.bank_account_read"]
        assert [(r.actor, r.resource_id) for r in reads] == [("cashier", refund_id)] * 2
        assert all(account["account_no"] not in str((r.before, r.after, r.note)) for r in records)
        assert (await audit.verify_chain(session)).ok


TRANSFER = {
    "amount_micros": 10 * YUAN,
    "payer_note": "转账回单",
    "voucher": {"filename": "test.png", "content_type": "image/png", "data_base64": "iVBORw=="},
}


async def test_voucher_invalid_amount_and_aborted_order(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    payment_vouchers: VoucherStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = await _org(pay, idp, sessionmaker, "customer")
    url = f"/api/v1/customer-orgs/{org}/bank-transfers"
    customer = idp.customer_headers("customer")
    r = await pay.post(url, headers=customer, json=TRANSFER | {"amount_micros": 12_345})
    assert r.status_code == 422 and not payment_vouchers.objects

    async def fail(*args: Any, **kwargs: Any) -> None:
        assert payment_vouchers.objects
        raise RuntimeError("order rejected")

    monkeypatch.setattr(service, "new_order", fail)
    with pytest.raises(RuntimeError, match="order rejected"):
        await pay.post(url, headers=customer, json=TRANSFER)
    assert not payment_vouchers.objects

    # 对象存储删除暂时不可用。保留标记，到期前不删，恢复后清理可重复执行。
    payment_vouchers.fail_delete = True
    with pytest.raises(RuntimeError, match="order rejected"):
        await pay.post(url, headers=customer, json=TRANSFER)
    assert len(payment_vouchers.objects) == 1
    payment_vouchers.fail_delete = False
    async with sessionmaker() as session, session.begin():
        assert list(await session.scalars(select(PendingVoucher.key))) == list(
            payment_vouchers.objects
        )
        assert await vouchers.reclaim(session, payment_vouchers) == 0
        later = datetime.now(UTC) + timedelta(hours=2)
        assert await vouchers.reclaim(session, payment_vouchers, now=later) == 1
        assert await vouchers.reclaim(session, payment_vouchers, now=later) == 0
    assert not payment_vouchers.objects


@pytest.mark.parametrize("committed", [False, True])
async def test_uncertain_commit_only_reclaims_unreferenced_voucher(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    payment_vouchers: VoucherStore,
    monkeypatch: pytest.MonkeyPatch,
    committed: bool,
) -> None:
    org = await _org(pay, idp, sessionmaker, "customer")
    original = AsyncSession.commit
    interrupted = False

    async def uncertain(session: AsyncSession) -> None:
        nonlocal interrupted
        if not interrupted and any(isinstance(item, PendingVoucher) for item in session.deleted):
            interrupted = True
            if committed:
                await original(session)
            raise OSError("commit ack lost")
        await original(session)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", uncertain)
        with pytest.raises(OSError, match="commit ack lost"):
            await pay.post(
                f"/api/v1/customer-orgs/{org}/bank-transfers",
                headers=idp.customer_headers("customer"),
                json=TRANSFER,
            )
    async with sessionmaker() as session, session.begin():
        order = await session.scalar(select(PaymentOrder))
        assert (order is not None) == committed
        assert await session.scalar(select(PendingVoucher.key)) is None
        if order:
            assert order.voucher_key and order.voucher_key in payment_vouchers.objects
            # 即使有残留标记，已被订单引用的凭证也不允许删除。
            session.add(PendingVoucher(key=order.voucher_key))
            later = datetime.now(UTC) + timedelta(hours=2)
            assert await vouchers.reclaim(session, payment_vouchers, now=later) == 0
    assert len(payment_vouchers.objects) == int(committed)
