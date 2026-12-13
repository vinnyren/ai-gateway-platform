"""模拟渠道：只在非生产环境、配置了密钥时启用，供端到端与演练走完整的回调 → 入账链路。

回调报文是 JSON，头部 X-Sandbox-Signature 是 HMAC-SHA256(密钥, 报文)。渠道侧没有真实状态：
查单一律「未支付」，对账单为空（三方对账把模拟渠道单列，不算差异），退款立即成功。
"""

import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import date

from gw_domain.payments import Channel
from portal_api.payments.base import (
    Ack,
    BillRow,
    Checkout,
    Notice,
    NoticeError,
    RefundOutcome,
    TradeQuery,
    TradeState,
)

SIGNATURE_HEADER = "X-Sandbox-Signature"


class SandboxGateway:
    channel = Channel.SANDBOX

    def __init__(self, secret: str) -> None:
        if len(secret) < 16:
            raise ValueError("sandbox payment secret must be at least 16 characters")
        self._secret = secret.encode()

    async def aclose(self) -> None:
        return None

    def signed_notice(
        self, out_trade_no: str, amount_micros: int, *, paid: bool = True
    ) -> tuple[dict[str, str], bytes]:
        body = json.dumps(
            {
                "out_trade_no": out_trade_no,
                "trade_no": f"SBX{out_trade_no}",
                "amount_micros": amount_micros,
                "paid": paid,
            }
        ).encode()
        digest = hmac.new(self._secret, body, hashlib.sha256).hexdigest()
        return {SIGNATURE_HEADER: digest}, body

    async def create(self, out_trade_no: str, amount_micros: int, subject: str) -> Checkout:
        return Checkout(pay_url=f"sandbox://pay/{out_trade_no}")

    def parse_notice(self, headers: Mapping[str, str], body: bytes) -> Notice:
        given = next((v for k, v in headers.items() if k.lower() == SIGNATURE_HEADER.lower()), "")
        expected = hmac.new(self._secret, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(given, expected):
            raise NoticeError("sandbox notice signature invalid")
        try:
            data = json.loads(body)
            return Notice(
                out_trade_no=str(data["out_trade_no"]),
                provider_trade_no=str(data["trade_no"]),
                amount_micros=int(data["amount_micros"]),
                paid=bool(data["paid"]),
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise NoticeError("malformed sandbox notice") from exc

    def ack(self) -> Ack:
        return Ack(200, "text/plain", "success")

    async def query(self, out_trade_no: str) -> TradeQuery:
        return TradeQuery(TradeState.PENDING)

    async def bill(self, day: date) -> list[BillRow]:
        return []

    async def refund(
        self, out_trade_no: str, refund_no: str, amount_micros: int, total_micros: int
    ) -> RefundOutcome:
        return RefundOutcome(True, False, f"SBXR{refund_no}")
