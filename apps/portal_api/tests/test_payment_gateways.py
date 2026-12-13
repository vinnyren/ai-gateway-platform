"""支付渠道适配器：用自己生成的密钥扮演渠道，验证签名、验签、解密、查单、退款与账单解析。"""

import base64
import io
import json
import time
import zipfile
from datetime import date
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from portal_api.payments.alipay import AlipayGateway, sign_content
from portal_api.payments.base import BillKind, NoticeError, PaymentChannelError, TradeState
from portal_api.payments.keys import sign, verify
from portal_api.payments.wechat import WechatPayGateway


def _keypair() -> tuple[rsa.RSAPrivateKey, str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return key, private_pem, public_pem


@pytest.fixture(scope="module")
def merchant() -> tuple[rsa.RSAPrivateKey, str, str]:
    return _keypair()


@pytest.fixture(scope="module")
def provider() -> tuple[rsa.RSAPrivateKey, str, str]:
    return _keypair()


# ---- 支付宝 ----


class FakeAlipay:
    """校验请求签名，按方法返回带签名的应答。"""

    def __init__(self, merchant_public: str, provider_key: rsa.RSAPrivateKey) -> None:
        from portal_api.payments.keys import load_public_key

        self.merchant = load_public_key(merchant_public)
        self.key = provider_key
        self.replies: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, str]] = []
        self.bill_zip = b""

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=self.bill_zip)
        params = dict(parse_qsl(request.content.decode()))
        assert verify(self.merchant, sign_content(params), params["sign"]), "bad request sign"
        self.calls.append(params)
        method = params["method"]
        node = json.dumps(self.replies[method], ensure_ascii=False, separators=(",", ":"))
        body = f'{{"{method.replace(".", "_")}_response":{node},"sign":"{sign(self.key, node)}"}}'
        return httpx.Response(200, text=body)


def _alipay(merchant: Any, provider: Any, fake: FakeAlipay) -> AlipayGateway:
    return AlipayGateway(
        app_id="2021000000000001",
        private_key=merchant[1],
        alipay_public_key=provider[2],
        notify_url="https://portal.example/api/v1/payments/alipay/notify",
        client=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )


async def test_alipay_create_query_refund(merchant: Any, provider: Any) -> None:
    fake = FakeAlipay(merchant[2], provider[0])
    gateway = _alipay(merchant, provider, fake)
    fake.replies["alipay.trade.precreate"] = {"code": "10000", "qr_code": "https://qr/abc"}
    checkout = await gateway.create("GW1", 12_340_000, "充值")
    assert checkout.code_url == "https://qr/abc"
    biz = json.loads(fake.calls[-1]["biz_content"])
    assert biz["total_amount"] == "12.34" and fake.calls[-1]["notify_url"].endswith("/notify")

    fake.replies["alipay.trade.query"] = {
        "code": "10000",
        "trade_status": "TRADE_SUCCESS",
        "total_amount": "12.34",
        "trade_no": "2026121322001",
    }
    trade = await gateway.query("GW1")
    assert (trade.state, trade.amount_micros, trade.provider_trade_no) == (
        TradeState.PAID,
        12_340_000,
        "2026121322001",
    )
    fake.replies["alipay.trade.query"] = {
        "code": "40004",
        "sub_code": "ACQ.TRADE_NOT_EXIST",
        "sub_msg": "交易不存在",
    }
    assert (await gateway.query("GW1")).state is TradeState.PENDING
    fake.replies["alipay.trade.refund"] = {"code": "10000", "fund_change": "Y", "trade_no": "T"}
    assert (await gateway.refund("GW1", "r1", 10_000, 12_340_000)).done


async def test_alipay_rejects_forged_response(merchant: Any, provider: Any) -> None:
    forger = _keypair()
    fake = FakeAlipay(merchant[2], forger[0])  # 应答用别人的私钥签
    gateway = _alipay(merchant, provider, fake)
    fake.replies["alipay.trade.query"] = {"code": "10000", "trade_status": "TRADE_SUCCESS"}
    with pytest.raises(PaymentChannelError):
        await gateway.query("GW1")


def _alipay_notice(provider_key: rsa.RSAPrivateKey, **fields: str) -> bytes:
    params = {
        "app_id": "2021000000000001",
        "out_trade_no": "GW1",
        "trade_no": "2026121322001",
        "total_amount": "12.34",
        "trade_status": "TRADE_SUCCESS",
        "notify_id": "n1",
        "sign_type": "RSA2",
        **fields,
    }
    params["sign"] = sign(provider_key, sign_content(params, exclude=("sign", "sign_type")))
    return urlencode(params).encode()


async def test_alipay_notice(merchant: Any, provider: Any) -> None:
    gateway = _alipay(merchant, provider, FakeAlipay(merchant[2], provider[0]))
    notice = gateway.parse_notice({}, _alipay_notice(provider[0]))
    assert (notice.out_trade_no, notice.amount_micros, notice.paid) == ("GW1", 12_340_000, True)
    assert not gateway.parse_notice(
        {}, _alipay_notice(provider[0], trade_status="WAIT_BUYER_PAY")
    ).paid
    tampered = _alipay_notice(provider[0]).replace(b"12.34", b"99.99")
    with pytest.raises(NoticeError):
        gateway.parse_notice({}, tampered)
    with pytest.raises(NoticeError):
        gateway.parse_notice({}, _alipay_notice(provider[0], app_id="other"))
    assert gateway.ack().body == "success"


async def test_alipay_bill(merchant: Any, provider: Any) -> None:
    fake = FakeAlipay(merchant[2], provider[0])
    gateway = _alipay(merchant, provider, fake)
    csv_text = (
        "#支付宝业务明细查询\n#账号：[20880000]\n"
        "支付宝交易号,商户订单号,业务类型,商品名称,创建时间,完成时间,订单金额（元）,退款批次号/请求号\n"
        "2026121322001 ,GW1 ,交易 ,充值 ,2026-12-13 10:00:00,2026-12-13 10:00:05,12.34,\n"
        "2026121322001 ,GW1 ,退款 ,充值 ,2026-12-13 11:00:00,2026-12-13 11:00:01,-1.00,r1\n"
        "#-----------------------------------------业务明细列表结束\n"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("20880000_20261213_业务明细.csv", csv_text.encode("gbk"))
        archive.writestr("20880000_20261213_业务明细(汇总).csv", "汇总".encode("gbk"))
    fake.bill_zip = buffer.getvalue()
    fake.replies["alipay.data.dataservice.bill.downloadurl.query"] = {
        "code": "10000",
        "bill_download_url": "https://bill.example/x.zip",
    }
    rows = await gateway.bill(date(2026, 12, 13))
    assert [(r.kind, r.out_trade_no, r.amount_micros, r.refund_no) for r in rows] == [
        (BillKind.PAYMENT, "GW1", 12_340_000, None),
        (BillKind.REFUND, "GW1", 1_000_000, "r1"),
    ]


# ---- 微信支付 ----

APIV3_KEY = "0123456789abcdef0123456789abcdef"


class FakeWechat:
    def __init__(self, merchant_public: str, provider_key: rsa.RSAPrivateKey) -> None:
        from portal_api.payments.keys import load_public_key

        self.merchant = load_public_key(merchant_public)
        self.key = provider_key
        self.routes: dict[tuple[str, str], tuple[int, str]] = {}

    def signed_headers(self, body: str, ts: int | None = None) -> dict[str, str]:
        ts = int(time.time()) if ts is None else ts
        nonce = "n" * 16
        return {
            "Wechatpay-Timestamp": str(ts),
            "Wechatpay-Nonce": nonce,
            "Wechatpay-Signature": sign(self.key, f"{ts}\n{nonce}\n{body}\n"),
            "Wechatpay-Serial": "PUB_KEY_ID_1",
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        auth = request.headers["Authorization"]
        fields = dict(
            part.split("=", 1)
            for part in auth.removeprefix("WECHATPAY2-SHA256-RSA2048 ").split(",")
        )
        fields = {k: v.strip('"') for k, v in fields.items()}
        path = request.url.raw_path.decode()
        message = (
            f"{request.method}\n{path}\n{fields['timestamp']}\n{fields['nonce_str']}\n"
            f"{request.content.decode()}\n"
        )
        assert verify(self.merchant, message, fields["signature"]), "bad request sign"
        status, body = self.routes[(request.method, request.url.path)]
        return httpx.Response(status, text=body, headers=self.signed_headers(body))


def _wechat(merchant: Any, provider: Any, fake: FakeWechat) -> WechatPayGateway:
    return WechatPayGateway(
        mchid="1900000001",
        appid="wx123",
        serial_no="MERCHANT_SERIAL",
        private_key=merchant[1],
        platform_public_key=provider[2],
        platform_serial="PUB_KEY_ID_1",
        apiv3_key=APIV3_KEY,
        notify_url="https://portal.example/api/v1/payments/wechat/notify",
        client=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )


def _wechat_notice(
    fake: FakeWechat, trade: dict[str, Any], ts: int | None = None
) -> tuple[dict[str, str], bytes]:
    nonce = "abcdefghijkl"
    ciphertext = AESGCM(APIV3_KEY.encode()).encrypt(
        nonce.encode(), json.dumps(trade).encode(), b"transaction"
    )
    body = json.dumps(
        {
            "id": "evt1",
            "event_type": "TRANSACTION.SUCCESS",
            "resource": {
                "algorithm": "AEAD_AES_256_GCM",
                "ciphertext": base64.b64encode(ciphertext).decode(),
                "nonce": nonce,
                "associated_data": "transaction",
            },
        }
    )
    return fake.signed_headers(body, ts), body.encode()


TRADE = {
    "mchid": "1900000001",
    "out_trade_no": "GW2",
    "transaction_id": "4200001",
    "trade_state": "SUCCESS",
    "amount": {"total": 1234, "payer_total": 1234},
}


async def test_wechat_notice(merchant: Any, provider: Any) -> None:
    fake = FakeWechat(merchant[2], provider[0])
    gateway = _wechat(merchant, provider, fake)
    headers, body = _wechat_notice(fake, TRADE)
    notice = gateway.parse_notice(headers, body)
    assert (notice.out_trade_no, notice.amount_micros, notice.paid) == ("GW2", 12_340_000, True)
    with pytest.raises(NoticeError):  # 重放：时间戳超过 5 分钟
        gateway.parse_notice(*_wechat_notice(fake, TRADE, ts=int(time.time()) - 600))
    with pytest.raises(NoticeError):  # 篡改应答体
        gateway.parse_notice(headers, body.replace(b"evt1", b"evt2"))
    with pytest.raises(NoticeError):  # 别的商户
        gateway.parse_notice(*_wechat_notice(fake, {**TRADE, "mchid": "other"}))
    assert gateway.ack().status_code == 204


async def test_wechat_create_query_refund_bill(merchant: Any, provider: Any) -> None:
    fake = FakeWechat(merchant[2], provider[0])
    gateway = _wechat(merchant, provider, fake)
    fake.routes[("POST", "/v3/pay/transactions/native")] = (200, '{"code_url":"weixin://x"}')
    assert (await gateway.create("GW2", 12_340_000, "充值")).code_url == "weixin://x"
    path = "/v3/pay/transactions/out-trade-no/GW2"
    fake.routes[("GET", path)] = (404, '{"code":"ORDER_NOT_EXIST"}')
    assert (await gateway.query("GW2")).state is TradeState.PENDING
    fake.routes[("GET", path)] = (200, json.dumps(TRADE))
    trade = await gateway.query("GW2")
    assert (trade.state, trade.amount_micros) == (TradeState.PAID, 12_340_000)
    fake.routes[("POST", "/v3/refund/domestic/refunds")] = (
        200,
        '{"status":"PROCESSING","refund_id":"503"}',
    )
    outcome = await gateway.refund("GW2", "r2", 1_000_000, 12_340_000)
    assert outcome.pending and not outcome.done
    bill = (
        "交易时间,公众账号ID,商户号,特约商户号,设备号,微信订单号,商户订单号,用户标识,交易类型,"
        "交易状态,付款银行,货币种类,应结订单金额,代金券金额,微信退款单号,商户退款单号,退款金额,"
        "充值券退款金额,退款类型,退款状态,商品名称,商户数据包,手续费,费率,订单金额,申请退款金额,"
        "费率备注\n"
        "`2026-12-13 10:00:00,`wx123,`1900000001,`0,`,`4200001,`GW2,`o,`NATIVE,`SUCCESS,`CMB,"
        "`CNY,`12.34,`0.00,`0,`0,`0.00,`0.00,`,`,`充值,`,`0.07,`0.60%,`12.34,`0.00,`\n"
        "`2026-12-13 11:00:00,`wx123,`1900000001,`0,`,`4200001,`GW2,`o,`NATIVE,`REFUND,`CMB,"
        "`CNY,`0.00,`0.00,`503,`r2,`10.00,`0.00,`ORIGINAL,`SUCCESS,`充值,`,`0.00,`0.60%,"
        "`12.34,`10.00,`\n"
        "总交易单数,应结订单总金额,退款总金额\n`2,`12.34,`10.00\n"
    )
    fake.routes[("GET", "/v3/bill/tradebill")] = (
        200,
        json.dumps({"download_url": "https://api.mch.weixin.qq.com/v3/billdownload/file?t=1"}),
    )
    fake.routes[("GET", "/v3/billdownload/file")] = (200, bill)
    rows = await gateway.bill(date(2026, 12, 13))
    assert [(r.kind, r.out_trade_no, r.amount_micros, r.refund_no) for r in rows] == [
        (BillKind.PAYMENT, "GW2", 12_340_000, None),
        (BillKind.REFUND, "GW2", 10_000_000, "r2"),
    ]
