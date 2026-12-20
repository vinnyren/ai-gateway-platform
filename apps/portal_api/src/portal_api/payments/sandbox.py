"""模拟渠道：只在非生产环境、配置了密钥时启用，供端到端与演练走完整的回调 → 入账链路。

模拟渠道单独登记回执，查单与日对账由其读回，付款和退款均不接触真实渠道。
"""

import hashlib
import hmac
import json
from collections.abc import Mapping
from copy import copy
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.payments import Channel
from gw_domain.plans import BILLING_TZ
from portal_api.payments.base import (
    Ack,
    BillKind,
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
        self._factory: async_sessionmaker[AsyncSession] | None = None

    def bound(self, factory: async_sessionmaker[AsyncSession]) -> "SandboxGateway":
        instance = copy(self)
        instance._factory = factory
        return instance

    @staticmethod
    async def capture(session: AsyncSession, notice: Notice, *, delayed: bool = False) -> None:
        if not notice.paid or notice.amount_micros <= 0:
            return
        await session.execute(
            text("""
            INSERT INTO sandbox_receipt(trade,provider,amount_micros,delayed)
            VALUES(:trade,:provider,:amount,:delayed)
            ON CONFLICT(trade,refund) DO NOTHING
        """),
            {
                "trade": notice.out_trade_no,
                "provider": notice.provider_trade_no,
                "amount": notice.amount_micros,
                "delayed": delayed,
            },
        )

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
        if self._factory:
            async with self._factory() as db:
                row = (
                    await db.execute(
                        text("""
                    SELECT amount_micros,provider FROM sandbox_receipt
                    WHERE trade=:trade AND refund=''
                """),
                        {"trade": out_trade_no},
                    )
                ).first()
                if row:
                    return TradeQuery(TradeState.PAID, row.amount_micros, row.provider)
        return TradeQuery(TradeState.PENDING)

    async def bill(self, day: date) -> list[BillRow]:
        if self._factory is None:
            return []
        start = datetime(day.year, day.month, day.day, tzinfo=BILLING_TZ)
        async with self._factory() as db:
            rows = await db.execute(
                text("""
                SELECT * FROM sandbox_receipt WHERE captured_at>=:start AND captured_at<:stop
            """),
                {"start": start, "stop": start + timedelta(days=1)},
            )
            return [
                BillRow(
                    r.trade,
                    r.provider,
                    BillKind.REFUND if r.refund else BillKind.PAYMENT,
                    r.amount_micros,
                    r.refund or None,
                )
                for r in rows
            ]

    async def refund(
        self, out_trade_no: str, refund_no: str, amount_micros: int, total_micros: int
    ) -> RefundOutcome:
        if self._factory:
            async with self._factory.begin() as db:
                await db.execute(
                    text("""
                    INSERT INTO sandbox_receipt(trade,provider,amount_micros,refund)
                    VALUES(:trade,:provider,:amount,:refund)
                    ON CONFLICT(trade,refund) DO NOTHING
                """),
                    {
                        "trade": out_trade_no,
                        "provider": f"SBX{out_trade_no}",
                        "amount": amount_micros,
                        "refund": refund_no,
                    },
                )
        return RefundOutcome(True, False, f"SBXR{refund_no}")
