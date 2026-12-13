"""资金入口（方案 5.8、7.3）：支付单状态机、金额换算、兑换码。纯计算。

支付单（线上支付与对公转账共用一张表）的状态只能单向前进：

    线上：created ──回调或主动查单确认已付──▶ paid ──同一事务入账──▶ credited
                 └──金额与下单不符──▶ suspended（挂起，人工处理）
                 └──超时未付、渠道关单──▶ closed ──之后钱仍然到了──▶ suspended
    对公：submitted（客户上传凭证）──财务核对后经审批入账──▶ credited
                                   └──核对不符──▶ rejected

paid 与 credited 在同一个数据库事务里先后写入，外部看到的只有 credited；单独列出 paid 是为了
把「渠道确认已付」与「已入账」两件事在状态机上分开，便于审计与对账。

金额：平台内部一律微元；支付宝用「元」字符串（两位小数），微信支付用「分」整数，所以支付金额
必须是整分（10_000 微元的整数倍）。
"""

import base64
import hashlib
import secrets
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from gw_domain.ledger import Account

MICROS_PER_FEN = 10_000
MAX_ORDER_MICROS = 1_000_000 * 1_000_000  # 单笔上限 100 万元
REDEEM_CODE_BYTES = 16  # 128 bit


class PaymentError(ValueError):
    pass


class Channel(StrEnum):
    ALIPAY = "alipay"
    WECHAT = "wechat"
    BANK_TRANSFER = "bank_transfer"
    SANDBOX = "sandbox"  # 仅非生产环境：模拟渠道，供端到端与演练


CLEARING = {
    Channel.ALIPAY: Account.CLEARING_ALIPAY,
    Channel.WECHAT: Account.CLEARING_WECHAT,
    Channel.BANK_TRANSFER: Account.CLEARING_BANK_TRANSFER,
    # 模拟渠道的钱并不存在：记在对公转账待清算里，三方对账会把它单列出来
    Channel.SANDBOX: Account.CLEARING_BANK_TRANSFER,
}


class OrderStatus(StrEnum):
    CREATED = "created"
    SUBMITTED = "submitted"
    PAID = "paid"
    CREDITED = "credited"
    SUSPENDED = "suspended"
    CLOSED = "closed"
    REJECTED = "rejected"


_NEXT: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.CREATED: frozenset({OrderStatus.PAID, OrderStatus.SUSPENDED, OrderStatus.CLOSED}),
    OrderStatus.SUBMITTED: frozenset({OrderStatus.PAID, OrderStatus.REJECTED}),
    OrderStatus.PAID: frozenset({OrderStatus.CREDITED}),
    # 挂起的单由财务核实后人工入账（同样经审批）或关闭
    OrderStatus.SUSPENDED: frozenset({OrderStatus.PAID, OrderStatus.CLOSED}),
    OrderStatus.CREDITED: frozenset(),
    # 本地关单后钱仍然到了（用户在渠道超时前付款）：挂起，由财务核实后入账
    OrderStatus.CLOSED: frozenset({OrderStatus.SUSPENDED}),
    OrderStatus.REJECTED: frozenset(),
}


def can_move(current: OrderStatus, new: OrderStatus) -> bool:
    return new in _NEXT[current]


def check_move(current: OrderStatus, new: OrderStatus) -> None:
    if not can_move(current, new):
        raise PaymentError(f"payment order cannot move from {current} to {new}")


class RefundStatus(StrEnum):
    REQUESTED = "requested"  # 客户已申请，金额已冻结
    APPROVED = "approved"  # 已批准、已记退款流出，等待渠道退款或财务转账
    REFUNDED = "refunded"  # 钱已退回
    REJECTED = "rejected"  # 驳回，冻结金额回到实付余额


class RefundRoute(StrEnum):
    ORIGINAL = "original"  # 原路退回（线上支付单）
    BANK_TRANSFER = "bank_transfer"


def check_amount(amount_micros: int) -> None:
    if amount_micros <= 0 or amount_micros > MAX_ORDER_MICROS:
        raise PaymentError("amount must be positive and at most 1,000,000 yuan")
    if amount_micros % MICROS_PER_FEN:
        raise PaymentError("amount must be a whole number of fen (0.01 yuan)")


def to_fen(amount_micros: int) -> int:
    check_amount(amount_micros)
    return amount_micros // MICROS_PER_FEN


def from_fen(fen: int) -> int:
    if isinstance(fen, bool) or not isinstance(fen, int) or fen < 0:
        raise PaymentError("fen must be a non-negative integer")
    return fen * MICROS_PER_FEN


def to_yuan(amount_micros: int) -> str:
    """微元 → 「12.34」。"""
    fen = to_fen(amount_micros)
    return f"{fen // 100}.{fen % 100:02d}"


def from_yuan(text: str) -> int:
    """「12.34」→ 微元；最多两位小数，不接受负数与科学计数法。"""
    raw = text.strip()
    if not raw or any(c not in "0123456789." for c in raw):
        raise PaymentError(f"invalid yuan amount {text!r}")
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise PaymentError(f"invalid yuan amount {text!r}") from exc
    fen = value * 100
    if fen != fen.to_integral_value():
        raise PaymentError(f"yuan amount {text!r} has more than two decimals")
    return int(fen) * MICROS_PER_FEN


def new_out_trade_no(now: datetime) -> str:
    """商户订单号：GW＋日期＋20 位随机十六进制，32 位以内（两家渠道都允许）。"""
    return f"GW{now:%Y%m%d}{secrets.token_hex(10).upper()}"


def new_redeem_code() -> str:
    """兑换码：128 bit CSPRNG，Base32 去掉填充，按 5 位一组用短横分隔（26 位）。"""
    raw = base64.b32encode(secrets.token_bytes(REDEEM_CODE_BYTES)).decode().rstrip("=")
    return "-".join(raw[i : i + 5] for i in range(0, len(raw), 5))


def normalize_redeem_code(code: str) -> str:
    return "".join(c for c in code.upper() if c.isalnum())


def redeem_code_hash(code: str) -> str:
    """只存哈希。码本身有 128 bit 熵，不需要加盐或慢哈希。"""
    return hashlib.sha256(normalize_redeem_code(code).encode()).hexdigest()
