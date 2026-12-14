"""支付渠道的统一接口与数据形状。

所有渠道都只做「协议翻译」：签名、验签、金额单位换算、报文解析；状态机与入账在 service.py。
适配器从不信任回调里的金额以外的任何业务含义：回调只用来触发「校验 → 入账」，金额以渠道报文
为准与下单金额比对，不符即挂起。
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol

from gw_domain.payments import Channel


class PaymentChannelError(Exception):
    """渠道调用失败（网络、渠道报错、应答验签不过）。调用方据此重试或推后。"""


class NoticeError(Exception):
    """回调不可信（验签失败、商户号不符、报文损坏）。返回 400，渠道会重发。"""


class TradeState(StrEnum):
    PAID = "paid"
    PENDING = "pending"  # 未支付或渠道侧尚无此单
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class Checkout:
    """给客户的付款入口：二维码内容（扫码）或跳转链接。"""

    code_url: str | None = None
    pay_url: str | None = None


@dataclass(frozen=True, slots=True)
class Notice:
    out_trade_no: str
    provider_trade_no: str
    amount_micros: int
    paid: bool  # 回调报告的是「已付款」（其他事件类型只确认收到）


@dataclass(frozen=True, slots=True)
class TradeQuery:
    state: TradeState
    amount_micros: int | None = None
    provider_trade_no: str | None = None


class BillKind(StrEnum):
    PAYMENT = "payment"
    REFUND = "refund"


@dataclass(frozen=True, slots=True)
class BillRow:
    out_trade_no: str
    provider_trade_no: str
    kind: BillKind
    amount_micros: int  # 正数
    refund_no: str | None = None  # 退款行：商户退款单号


@dataclass(frozen=True, slots=True)
class RefundOutcome:
    done: bool  # 渠道已退款成功
    pending: bool  # 渠道受理、处理中（稍后再查）
    provider_refund_no: str | None = None


@dataclass(frozen=True, slots=True)
class Ack:
    status_code: int
    media_type: str
    body: str


class PaymentGateway(Protocol):
    channel: Channel

    async def create(self, out_trade_no: str, amount_micros: int, subject: str) -> Checkout: ...

    def parse_notice(self, headers: Mapping[str, str], body: bytes) -> Notice: ...

    def ack(self) -> Ack: ...

    async def query(self, out_trade_no: str) -> TradeQuery: ...

    async def bill(self, day: date) -> list[BillRow]: ...

    async def refund(
        self, out_trade_no: str, refund_no: str, amount_micros: int, total_micros: int
    ) -> RefundOutcome: ...

    async def aclose(self) -> None: ...
