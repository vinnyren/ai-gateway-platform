"""Private local acquiring service. Never fall back to the in-process journal on error."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from gw_domain.plans import BILLING_TZ
from portal_api.payments.base import (
    BillKind,
    BillRow,
    Checkout,
    PaymentChannelError,
    RefundOutcome,
    TradeQuery,
    TradeState,
)
from portal_api.payments.sandbox import SandboxGateway


class LocalGateway(SandboxGateway):
    def __init__(self, secret: str, socket: str) -> None:
        super().__init__(secret)
        self.socket = socket

    async def rpc(self, path: str, *, body: dict[str, Any] | None = None, **params: str) -> Any:
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=self.socket),
            trust_env=False,
            timeout=9,
            base_url="http://local",
        ) as client:
            try:
                response = await client.request(
                    "POST" if body else "GET", path, json=body, params=params
                )
                response.raise_for_status()
                return response.json()
            except (ValueError, httpx.HTTPError) as exc:
                raise PaymentChannelError("本机独立收付服务不可用或回执冲突") from exc

    async def create(self, out_trade_no: str, amount_micros: int, subject: str) -> Checkout:
        await self.rpc("/entry/order", body=dict(trade=out_trade_no, amount=amount_micros))
        return await super().create(out_trade_no, amount_micros, subject)

    async def collect(self, trade: str, amount: int, delayed: bool = False) -> None:
        await self.rpc("/entry/capture", body=dict(trade=trade, amount=amount, delayed=delayed))

    async def query(self, out_trade_no: str) -> TradeQuery:
        rows = await self.rpc("/journal", trade=out_trade_no)
        if not rows:
            return TradeQuery(TradeState.PENDING)
        return TradeQuery(TradeState.PAID, rows[0]["amount"], "SBX" + out_trade_no)

    async def bill(self, day: date) -> list[BillRow]:
        start = datetime(day.year, day.month, day.day, tzinfo=BILLING_TZ).astimezone(UTC)
        rows = await self.rpc(
            "/journal", start=start.isoformat(), end=(start + timedelta(days=1)).isoformat()
        )
        return [
            BillRow(
                r["trade"],
                "SBX" + r["trade"],
                BillKind.REFUND if r["ref"] else BillKind.PAYMENT,
                r["amount"],
                r["ref"] or None,
            )
            for r in rows
        ]

    async def refund(
        self, out_trade_no: str, refund_no: str, amount_micros: int, total_micros: int
    ) -> RefundOutcome:
        await self.rpc(
            "/entry/refund",
            body=dict(
                trade=out_trade_no, amount=amount_micros, total=total_micros, refund=refund_no
            ),
        )
        return await super().refund(out_trade_no, refund_no, amount_micros, total_micros)

    async def invoice(self, invoice: str, micros: int, red: bool) -> str:
        data = await self.rpc(
            "/entry/" + ("reverse" if red else "issue"), body=dict(trade=invoice, amount=micros)
        )
        return str(data["reference"])
