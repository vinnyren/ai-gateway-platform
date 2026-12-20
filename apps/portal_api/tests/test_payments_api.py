"""资金入口：线上支付（回调验签、幂等、金额校验挂起、主动查单、关单）、三方对账、对公转账、
兑换码（审批、一次导出、核销）、退款（冻结、审批、原路退回、驳回释放）。"""

import base64
import csv
import io
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import portal_api.payments.service as service
from gw_domain.payments import Channel
from gw_domain.plans import BILLING_TZ
from portal_api.models import CustomerOrgStatus
from portal_api.payments.base import (
    Ack,
    BillKind,
    BillRow,
    Checkout,
    Notice,
    PaymentChannelError,
    RefundOutcome,
    TradeQuery,
    TradeState,
)
from portal_api.payments.sandbox import SandboxGateway

SECRET = "sandbox-secret-for-tests"


class FakeChannel:
    """扮演支付宝：查单结果与账单由测试设定。"""

    channel = Channel.ALIPAY

    def __init__(self) -> None:
        self.trades: dict[str, TradeQuery] = {}
        self.failing: set[str] = set()
        self.bills: dict[date, list[BillRow]] = {}
        self.refunds: list[tuple[str, str, int]] = []

    async def aclose(self) -> None:
        return None

    async def create(self, out_trade_no: str, amount_micros: int, subject: str) -> Checkout:
        return Checkout(code_url=f"https://qr/{out_trade_no}")

    def parse_notice(self, headers: Mapping[str, str], body: bytes) -> Notice:
        raise AssertionError("not used")

    def ack(self) -> Ack:
        return Ack(200, "text/plain", "success")

    async def query(self, out_trade_no: str) -> TradeQuery:
        if out_trade_no in self.failing:
            raise PaymentChannelError("channel down")
        return self.trades.get(out_trade_no, TradeQuery(TradeState.PENDING))

    async def bill(self, day: date) -> list[BillRow]:
        return self.bills.get(day, [])

    async def refund(
        self, out_trade_no: str, refund_no: str, amount_micros: int, total_micros: int
    ) -> RefundOutcome:
        self.refunds.append((out_trade_no, refund_no, amount_micros))
        return RefundOutcome(True, False, f"R{refund_no[:6]}")


class MemoryVouchers:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, body: bytes) -> None:
        self.objects[key] = body

    async def get(self, key: str) -> bytes | None:
        return self.objects.get(key)


@pytest.fixture
def payment_channels() -> dict[Channel, Any]:
    return {Channel.SANDBOX: SandboxGateway(SECRET), Channel.ALIPAY: FakeChannel()}


@pytest.fixture
def payment_vouchers() -> MemoryVouchers:
    return MemoryVouchers()


@pytest.fixture
def channels(payment_channels: dict[Channel, Any]) -> dict[Channel, Any]:
    return payment_channels


@pytest.fixture
def pay(payment_client: httpx.AsyncClient) -> httpx.AsyncClient:
    return payment_client


async def _org(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    sub: str,
) -> str:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub),
    )
    assert r.status_code == 201, r.text
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE customer_org SET status = :s WHERE id = :id"),
            {"s": CustomerOrgStatus.ACTIVE.value, "id": uuid.UUID(r.json()["id"])},
        )
    org_id: str = r.json()["id"]
    return org_id


async def _balance(client: httpx.AsyncClient, idp: FakeIdP, org: str) -> dict[str, int]:
    headers = idp.headers("fin-r", ["finance"])
    r = await client.get(f"/api/v1/customer-orgs/{org}/balance", headers=headers)
    assert r.status_code == 200, r.text
    balance: dict[str, int] = r.json()
    return balance


async def _approve(
    client: httpx.AsyncClient, approval: httpx.Response, checker: dict[str, str]
) -> httpx.Response:
    assert approval.status_code == 201, approval.text
    return await client.post(
        f"/api/v1/approvals/{approval.json()['id']}/approve", json={}, headers=checker
    )


async def _sandbox_paid(
    client: httpx.AsyncClient, idp: FakeIdP, org: str, sub: str, amount: int
) -> dict[str, Any]:
    headers = idp.customer_headers(sub)
    r = await client.post(
        f"/api/v1/customer-orgs/{org}/payment-orders",
        json={"channel": "sandbox", "amount_micros": amount},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    no = r.json()["order"]["out_trade_no"]
    r = await client.post(f"/api/v1/payments/sandbox/orders/{no}/pay", json={}, headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "credited", r.text
    order: dict[str, Any] = r.json()
    return order


async def test_online_payment_notice_is_verified_idempotent_and_amount_checked(
    pay: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org = await _org(pay, idp, sessionmaker, "ann")
    ann = idp.customer_headers("ann")
    r = await pay.post(
        f"/api/v1/customer-orgs/{org}/payment-orders",
        json={"channel": "wechat", "amount_micros": 10_000},
        headers=ann,
    )
    assert r.status_code == 409  # 未启用的渠道
    r = await pay.post(
        f"/api/v1/customer-orgs/{org}/payment-orders",
        json={"channel": "sandbox", "amount_micros": 12_345},
        headers=ann,
    )
    assert r.status_code == 422  # 不是整分
    order = await _sandbox_paid(pay, idp, org, "ann", 100_000_000)
    assert (await _balance(pay, idp, org))["paid_micros"] == 100_000_000

    sandbox = SandboxGateway(SECRET)
    headers, body = sandbox.signed_notice(order["out_trade_no"], 100_000_000)
    for _ in range(2):  # 渠道重复通知：应答成功，不重复入账
        r = await pay.post("/api/v1/payments/sandbox/notify", content=body, headers=headers)
        assert r.status_code == 200 and r.text == "success"
    assert (await _balance(pay, idp, org))["paid_micros"] == 100_000_000
    forged = {**headers, "X-Sandbox-Signature": "0" * 64}
    r = await pay.post("/api/v1/payments/sandbox/notify", content=body, headers=forged)
    assert r.status_code == 400

    # 金额不符：挂起、不入账；财务核实后经审批按实收入账
    r = await pay.post(
        f"/api/v1/customer-orgs/{org}/payment-orders",
        json={"channel": "sandbox", "amount_micros": 50_000_000},
        headers=ann,
    )
    no = r.json()["order"]["out_trade_no"]
    r = await pay.post(
        f"/api/v1/payments/sandbox/orders/{no}/pay", json={"amount_micros": 500_000}, headers=ann
    )
    assert r.json()["status"] == "suspended"
    assert (await _balance(pay, idp, org))["paid_micros"] == 100_000_000
    fin1, fin2 = idp.headers("fin-1", ["finance"]), idp.headers("fin-2", ["finance"])
    request = await pay.post(
        f"/api/v1/payment-orders/{r.json()['id']}/credit-requests",
        json={"received_micros": 500_000, "bank_reference": "ignored", "reason": "核实到账 5 角"},
        headers=fin1,
    )
    assert (await _approve(pay, request, fin1)).status_code == 403  # 不能自己复核
    assert (
        await pay.post(f"/api/v1/approvals/{request.json()['id']}/approve", json={}, headers=fin2)
    ).status_code == 200
    assert (await _balance(pay, idp, org))["paid_micros"] == 100_500_000
    orders = (await pay.get(f"/api/v1/customer-orgs/{org}/payment-orders", headers=ann)).json()
    assert sorted(o["status"] for o in orders) == ["credited", "credited"]
    # 每笔到账通知一次：重复的渠道通知不重复通知，审批入账按实收金额
    notices = (await pay.get(f"/api/v1/customer-orgs/{org}/notifications", headers=ann)).json()
    assert [n["title"] for n in notices["items"]] == ["充值 ¥0.50 已到账", "充值 ¥100.00 已到账"]


async def test_poll_pending_credits_and_closes(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    channels: dict[Channel, Any],
) -> None:
    org = await _org(pay, idp, sessionmaker, "bob")
    bob = idp.customer_headers("bob")
    created = []
    for amount in (20_000_000, 30_000_000, 40_000_000):
        r = await pay.post(
            f"/api/v1/customer-orgs/{org}/payment-orders",
            json={"channel": "alipay", "amount_micros": amount},
            headers=bob,
        )
        assert r.status_code == 201 and r.json()["code_url"].startswith("https://qr/")
        created.append(r.json()["order"])
    paid, stale, fresh = created
    fake: FakeChannel = channels[Channel.ALIPAY]
    fake.trades[paid["out_trade_no"]] = TradeQuery(TradeState.PAID, 20_000_000, "ALI-1")
    fake.trades[fresh["out_trade_no"]] = TradeQuery(TradeState.PAID, 40_000_000, "ALI-3")
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text(
                "UPDATE payment_order SET created_at = now() - interval '10 minutes'"
                " WHERE out_trade_no = :n"
            ),
            {"n": paid["out_trade_no"]},
        )
        await session.execute(
            text(
                "UPDATE payment_order SET created_at = now() - interval '2 days'"
                " WHERE out_trade_no = :n"
            ),
            {"n": stale["out_trade_no"]},
        )
    result = await service.poll_pending(sessionmaker, channels)
    # 刚下单的不查（回调还可能到）；10 分钟的已付即入账；2 天的仍未付即关单
    assert (result.credited, result.closed) == (1, 1)
    statuses = {
        o["out_trade_no"]: o["status"]
        for o in (await pay.get(f"/api/v1/customer-orgs/{org}/payment-orders", headers=bob)).json()
    }
    assert statuses == {
        paid["out_trade_no"]: "credited",
        stale["out_trade_no"]: "closed",
        fresh["out_trade_no"]: "created",
    }
    assert (await _balance(pay, idp, org))["paid_micros"] == 20_000_000

    # 三方对账：账单与支付单、账本一致即零差异；多出、缺少、金额不符都报差异
    today = datetime.now(BILLING_TZ).date()
    fake.bills[today] = [BillRow(paid["out_trade_no"], "ALI-1", BillKind.PAYMENT, 20_000_000)]
    report = await service.reconcile(sessionmaker, channels, today)
    assert report.ok and report.checked == 1, report.differences
    fake.bills[today] = [
        BillRow(paid["out_trade_no"], "ALI-1", BillKind.PAYMENT, 19_000_000),
        BillRow("GW-UNKNOWN", "ALI-9", BillKind.PAYMENT, 1_000_000),
    ]
    report = await service.reconcile(sessionmaker, channels, today)
    assert sorted(d["kind"] for d in report.differences) == ["amount_mismatch", "bill_only"]
    fake.bills[today] = []
    report = await service.reconcile(sessionmaker, channels, today)
    assert [d["kind"] for d in report.differences] == ["order_only"]


async def test_poll_rotates_through_backlog_past_failing_orders(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    channels: dict[Channel, Any],
) -> None:
    """积压超过一批时轮流查：最老的单查单一直失败，也不会挡住后面已付的单。"""
    org = await _org(pay, idp, sessionmaker, "bob")
    bob = idp.customer_headers("bob")
    orders = []
    for minutes in (30, 20):
        r = await pay.post(
            f"/api/v1/customer-orgs/{org}/payment-orders",
            json={"channel": "alipay", "amount_micros": 10_000_000},
            headers=bob,
        )
        order = r.json()["order"]
        async with sessionmaker() as session, session.begin():
            await session.execute(
                text(
                    "UPDATE payment_order SET created_at = now() - make_interval(mins => :m)"
                    " WHERE out_trade_no = :n"
                ),
                {"m": minutes, "n": order["out_trade_no"]},
            )
        orders.append(order)
    broken, paid = orders
    fake: FakeChannel = channels[Channel.ALIPAY]
    fake.failing.add(broken["out_trade_no"])
    fake.trades[paid["out_trade_no"]] = TradeQuery(TradeState.PAID, 10_000_000, "ALI-7")

    first = await service.poll_pending(sessionmaker, channels, limit=1)
    assert (first.failed, first.credited) == (1, 0)
    second = await service.poll_pending(sessionmaker, channels, limit=1)
    assert (second.failed, second.credited) == (0, 1)
    assert (await _balance(pay, idp, org))["paid_micros"] == 10_000_000


async def test_bank_transfer_with_voucher(
    pay: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org = await _org(pay, idp, sessionmaker, "cat")
    cat = idp.customer_headers("cat")
    voucher = {
        "filename": "回单.png",
        "content_type": "image/png",
        "data_base64": base64.b64encode(b"\x89PNG fake").decode(),
    }
    url = f"/api/v1/customer-orgs/{org}/bank-transfers"
    r = await pay.post(
        url,
        json={"amount_micros": 500_000_000, "payer_note": "某某公司 尾号 1234", "voucher": voucher},
        headers=cat,
    )
    assert r.status_code == 201 and r.json()["status"] == "submitted", r.text
    order = r.json()
    fin1, fin2 = idp.headers("fin-1", ["finance"]), idp.headers("fin-2", ["finance"])
    submitted = (await pay.get("/api/v1/payment-orders?status=submitted", headers=fin1)).json()
    assert [o["id"] for o in submitted] == [order["id"]]
    r = await pay.get(f"/api/v1/payment-orders/{order['id']}/voucher", headers=fin1)
    assert r.content == b"\x89PNG fake"
    assert (await pay.get("/api/v1/payment-orders", headers=cat)).status_code == 403
    request = await pay.post(
        f"/api/v1/payment-orders/{order['id']}/credit-requests",
        json={"received_micros": 500_000_000, "bank_reference": "BANK-001", "reason": "已核流水"},
        headers=fin1,
    )
    assert (await _approve(pay, request, fin2)).status_code == 200
    assert (await _balance(pay, idp, org))["paid_micros"] == 500_000_000
    # 同一条银行流水不能入账两次
    r = await pay.post(
        url,
        json={"amount_micros": 500_000_000, "payer_note": "重复", "voucher": voucher},
        headers=cat,
    )
    again = await pay.post(
        f"/api/v1/payment-orders/{r.json()['id']}/credit-requests",
        json={"received_micros": 500_000_000, "bank_reference": "BANK-001", "reason": "x"},
        headers=fin1,
    )
    assert (await _approve(pay, again, fin2)).status_code == 409
    r = await pay.post(
        f"/api/v1/payment-orders/{r.json()['id']}/reject", json={"note": "重复凭证"}, headers=fin1
    )
    assert r.status_code == 409  # 有待审的入账单时不能驳回
    assert (await _balance(pay, idp, org))["paid_micros"] == 500_000_000


async def test_redeem_codes(
    pay: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    ops, fin = idp.headers("ops-1", ["operations"]), idp.headers("fin-1", ["finance"])
    expires = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    batches = {}
    for nature, face in (("gifted", 5_000_000), ("paid", 100_000_000)):
        request = await pay.post(
            "/api/v1/redeem-batches/requests",
            json={
                "fund_nature": nature,
                "face_value_micros": face,
                "quantity": 3,
                "expires_at": expires,
                "memo": f"{nature} 批次",
                "reason": "活动",
            },
            headers=ops,
        )
        assert (await _approve(pay, request, fin)).status_code == 200
        batches[nature] = request.json()["target_id"]
    r = await pay.post(f"/api/v1/redeem-batches/{batches['gifted']}/export", headers=fin)
    assert r.status_code == 403  # 只有运营导出
    r = await pay.post(f"/api/v1/redeem-batches/{batches['gifted']}/export", headers=ops)
    assert r.status_code == 200
    gifted_codes = [row["code"] for row in csv.DictReader(io.StringIO(r.text))]
    assert len(gifted_codes) == 3
    r = await pay.post(f"/api/v1/redeem-batches/{batches['gifted']}/export", headers=ops)
    assert r.status_code == 409  # 只能导出一次
    r = await pay.post(f"/api/v1/redeem-batches/{batches['paid']}/export", headers=ops)
    paid_code = next(csv.DictReader(io.StringIO(r.text)))["code"]
    async with sessionmaker() as session:
        stored = await session.scalar(
            text("SELECT count(*) FROM redeem_code WHERE code_hash = :c"), {"c": gifted_codes[0]}
        )
    assert stored == 0  # 库里没有明文

    org = await _org(pay, idp, sessionmaker, "dan")
    dan = idp.customer_headers("dan")
    url = f"/api/v1/customer-orgs/{org}/redemptions"
    r = await pay.post(url, json={"code": gifted_codes[0].lower()}, headers=dan)
    assert r.status_code == 200 and r.json() == {
        "fund_nature": "gifted",
        "amount_micros": 5_000_000,
    }
    assert (await pay.post(url, json={"code": gifted_codes[0]}, headers=dan)).status_code == 404
    assert (await pay.post(url, json={"code": "AAAAA-BBBBB-CCCCC"}, headers=dan)).status_code == 404
    assert (await pay.post(url, json={"code": paid_code}, headers=dan)).status_code == 200
    balance = await _balance(pay, idp, org)
    assert (balance["gifted_micros"], balance["paid_micros"]) == (5_000_000, 100_000_000)


async def test_refunds(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    channels: dict[Channel, Any],
) -> None:
    org = await _org(pay, idp, sessionmaker, "eve")
    eve = idp.customer_headers("eve")
    order = await _sandbox_paid(pay, idp, org, "eve", 100_000_000)
    url = f"/api/v1/customer-orgs/{org}/refund-requests"
    original = {"route": "original", "payment_order_id": order["id"], "reason": "不用了"}
    r = await pay.post(url, json={**original, "amount_micros": 120_000_000}, headers=eve)
    assert r.status_code == 402  # 超过实付余额
    r = await pay.post(url, json={**original, "amount_micros": 60_000_000}, headers=eve)
    assert r.status_code == 201, r.text
    refund = r.json()
    balance = await _balance(pay, idp, org)
    assert (balance["paid_micros"], balance["refunding_micros"]) == (40_000_000, 60_000_000)
    r = await pay.post(url, json={**original, "amount_micros": 50_000_000}, headers=eve)
    assert r.status_code == 402  # 已冻结的部分不能重复申请

    fin1, fin2 = idp.headers("fin-1", ["finance"]), idp.headers("fin-2", ["finance"])
    request = await pay.post(
        f"/api/v1/refund-orders/{refund['id']}/approval-requests",
        json={"reason": "符合退款条款"},
        headers=fin1,
    )
    r = await pay.post(
        f"/api/v1/refund-orders/{refund['id']}/reject", json={"note": "x"}, headers=fin1
    )
    assert r.status_code == 409  # 审批中不能驳回
    assert (await _approve(pay, request, fin2)).status_code == 200
    run = await service.execute_refunds(sessionmaker, channels)
    assert run.refunded == 1
    report = await pay.get("/api/v1/payments/sandbox/reconciliation", headers=fin1)
    assert report.json()["checked"] == 2 and not report.json()["differences"]
    refunds = (await pay.get(f"/api/v1/customer-orgs/{org}/refund-orders", headers=eve)).json()
    assert [(x["status"], x["amount_micros"]) for x in refunds] == [("refunded", 60_000_000)]
    balance = await _balance(pay, idp, org)
    assert (balance["paid_micros"], balance["refunding_micros"]) == (40_000_000, 0)

    # 对公转账退款被驳回：冻结的钱回到实付余额
    r = await pay.post(
        url,
        json={
            "route": "bank_transfer",
            "amount_micros": 10_000_000,
            "bank_account": {
                "account_name": "某某",
                "account_no": "6222000011112222",
                "bank_name": "某银行",
            },
            "reason": "x",
        },
        headers=eve,
    )
    assert r.status_code == 201, r.text
    r = await pay.post(
        f"/api/v1/refund-orders/{r.json()['id']}/reject", json={"note": "条款不符"}, headers=fin1
    )
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    balance = await _balance(pay, idp, org)
    assert (balance["paid_micros"], balance["refunding_micros"]) == (40_000_000, 0)


async def test_sandbox_dropped_callback_recovery_and_reconciliation(
    pay: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    channels: dict[Channel, Any],
) -> None:
    import asyncio

    org = await _org(pay, idp, sessionmaker, "lost")
    own = idp.customer_headers("lost")
    finance = idp.headers("operator", ["finance"])
    other = idp.customer_headers("other")
    for manual in [True, False]:
        order = (
            await pay.post(
                f"/api/v1/customer-orgs/{org}/payment-orders",
                headers=own,
                json={"channel": "sandbox", "amount_micros": 1000000},
            )
        ).json()["order"]
        trade = order["out_trade_no"]
        base = f"/api/v1/payments/sandbox/orders/{trade}"
        report = "/api/v1/payments/sandbox/reconciliation"
        assert (await pay.post(base + "/delay", headers=other)).status_code == 403
        assert (await pay.post(base + "/delay", headers=own)).json()["status"] == "created"
        assert (await pay.get(report, headers=own)).status_code == 403
        d = (await pay.get(report, headers=finance)).json()
        assert d["differences"] == [{"kind": "not_credited", "ref": trade}]
        if manual:
            req = {"note": "补单演练"}
            assert (await pay.post(base + "/recover", headers=own, json=req)).status_code == 403
            runs = await asyncio.gather(
                *(pay.post(base + "/recover", headers=finance, json=req) for _ in range(2))
            )
            assert sum(r.json()["credited"] for r in runs) == 1
        else:
            execution = await service.poll_pending(
                sessionmaker, channels, now=datetime.now(UTC) + timedelta(minutes=6)
            )
            assert execution.credited == 1
        for _ in range(2):
            assert (await pay.post(base + "/pay", headers=own, json={})).json()[
                "status"
            ] == "credited"
        d = (await pay.get(report, headers=finance)).json()
        assert not d["differences"] and d["receipts"][0]["delayed"]
        assert (await _balance(pay, idp, org))["paid_micros"] == (1000000 if manual else 2000000)
