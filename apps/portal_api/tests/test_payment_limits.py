"""单日充值与退款上限：平台参数（财务可调、入审计）、按组织按日累计、超限拒绝并记审计。"""

import base64
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_payments_api import SECRET, MemoryVouchers, _org, _sandbox_paid

from gw_domain.payments import Channel
from portal_api.payments.sandbox import SandboxGateway

YUAN = 1_000_000


@pytest.fixture
def payment_channels() -> dict[Channel, Any]:
    return {Channel.SANDBOX: SandboxGateway(SECRET)}


@pytest.fixture
def payment_vouchers() -> MemoryVouchers:
    return MemoryVouchers()


async def _rejections(sessionmaker: async_sessionmaker[AsyncSession]) -> list[tuple[str, Any]]:
    async with sessionmaker() as session:
        rows = await session.execute(
            text(
                "SELECT action, after FROM audit_log WHERE action LIKE '%.limit_exceeded' "
                "ORDER BY id"
            )
        )
        return [(r.action, r.after) for r in rows]


async def test_daily_limits_are_configurable_and_enforced(
    payment_client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    payment_vouchers: MemoryVouchers,
) -> None:
    pay = payment_client
    fin = idp.headers("fin-1", ["finance"])
    url = "/api/v1/billing-settings/payment-limits"
    r = await pay.get(url, headers=fin)
    assert r.json() == {"topup_daily_micros": 200_000 * YUAN, "refund_daily_micros": 50_000 * YUAN}

    limits = {"topup_daily_micros": 150 * YUAN, "refund_daily_micros": 40 * YUAN, "note": "风控"}
    r = await pay.put(url, json=limits, headers=idp.headers("ops-1", ["operations"]))
    assert r.status_code == 403  # 只有财务能改
    r = await pay.put(url, json=limits, headers=fin)
    assert r.status_code == 200, r.text
    async with sessionmaker() as session:
        changed = await session.scalar(
            text("SELECT count(*) FROM audit_log WHERE action = 'platform_setting.set'")
        )
    assert changed == 2

    org = await _org(pay, idp, sessionmaker, "lim")
    cust = idp.customer_headers("lim")
    orders = f"/api/v1/customer-orgs/{org}/payment-orders"
    await _sandbox_paid(pay, idp, org, "lim", 100 * YUAN)
    r = await pay.post(
        orders, json={"channel": "sandbox", "amount_micros": 60 * YUAN}, headers=cust
    )
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "daily top-up limit exceeded: 100.00 of 150.00 CNY already used today"
    )
    await _sandbox_paid(pay, idp, org, "lim", 50 * YUAN)  # 正好到上限

    # 对公转账：超限在上传回单之前就被拒绝
    r = await pay.post(
        f"/api/v1/customer-orgs/{org}/bank-transfers",
        json={
            "amount_micros": 1 * YUAN,
            "payer_note": "某某公司",
            "voucher": {
                "filename": "回单.png",
                "content_type": "image/png",
                "data_base64": base64.b64encode(b"png").decode(),
            },
        },
        headers=cust,
    )
    assert r.status_code == 409, r.text
    assert payment_vouchers.objects == {}

    r = await pay.get(f"/api/v1/customer-orgs/{org}/payment-limits", headers=cust)
    assert r.json() == {
        "topup_daily_micros": 150 * YUAN,
        "refund_daily_micros": 40 * YUAN,
        "topup_used_micros": 150 * YUAN,
        "refund_used_micros": 0,
    }

    refunds = f"/api/v1/customer-orgs/{org}/refund-requests"
    bank = {"account_name": "某某公司", "account_no": "6222000000000000", "bank_name": "某银行"}
    body = {"route": "bank_transfer", "bank_account": bank, "reason": "不用了"}
    r = await pay.post(refunds, json={**body, "amount_micros": 30 * YUAN}, headers=cust)
    assert r.status_code == 201, r.text
    first = r.json()["id"]
    r = await pay.post(refunds, json={**body, "amount_micros": 20 * YUAN}, headers=cust)
    assert r.status_code == 409
    # 被驳回的退款不占额度
    r = await pay.post(f"/api/v1/refund-orders/{first}/reject", json={"note": "x"}, headers=fin)
    assert r.status_code == 200, r.text
    r = await pay.post(refunds, json={**body, "amount_micros": 20 * YUAN}, headers=cust)
    assert r.status_code == 201, r.text

    assert await _rejections(sessionmaker) == [
        (
            "payment.limit_exceeded",
            {
                "channel": "sandbox",
                "amount_micros": 60 * YUAN,
                "used_micros": 100 * YUAN,
                "limit_micros": 150 * YUAN,
            },
        ),
        (
            "payment.limit_exceeded",
            {
                "channel": "bank_transfer",
                "amount_micros": 1 * YUAN,
                "used_micros": 150 * YUAN,
                "limit_micros": 150 * YUAN,
            },
        ),
        (
            "refund.limit_exceeded",
            {
                "route": "bank_transfer",
                "amount_micros": 20 * YUAN,
                "used_micros": 30 * YUAN,
                "limit_micros": 40 * YUAN,
            },
        ),
    ]

    # 0 表示不限
    r = await pay.put(url, json=limits | {"topup_daily_micros": 0}, headers=fin)
    assert r.status_code == 200
    r = await pay.post(
        orders, json={"channel": "sandbox", "amount_micros": 10_000 * YUAN}, headers=cust
    )
    assert r.status_code == 201, r.text


async def test_daily_limits_persist_full_micros_range(
    payment_client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    url = "/api/v1/billing-settings/payment-limits"
    finance = idp.headers("cashier", ["finance"])
    for limit, refund in [(201_000 * YUAN, 89_000 * YUAN), (10**17, 10**17), (0, 0)]:
        values = {"topup_daily_micros": limit, "refund_daily_micros": refund}
        response = await payment_client.put(
            url, headers=finance, json=values | {"note": "微元上限"}
        )
        assert response.status_code == 200 and response.json() == values
        assert (await payment_client.get(url, headers=finance)).json() == values
    too_high = {"topup_daily_micros": 10**17 + 1, "refund_daily_micros": 0, "note": "超出上限"}
    assert (await payment_client.put(url, headers=finance, json=too_high)).status_code == 422
    async with sessionmaker() as session:
        changes = await session.scalar(
            text("SELECT count(*) FROM audit_log WHERE action = 'platform_setting.set'")
        )
    assert changes == 6
