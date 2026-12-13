"""账本（方案 5.8、ADR-0005）：双分录科目、借贷平衡的交易、客户组织余额与消费扣减顺序。

记账约定：分录金额以「借方为正、贷方为负」记，单位微元；每笔交易的分录合计为零。
客户组织的实付余额、赠送余额是平台对客户的负债（贷方增加），应收（授信透支）是平台的资产
（借方增加）。面向客户展示时一律换成「客户视角」的正数：余额多少、欠多少。

纯计算，不碰存储：门户把这里构造的交易写入 PG，数据库约束兜底借贷平衡。
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum


class Account(StrEnum):
    # 客户组织科目（每个客户组织一套）
    ORG_PAID = "org_paid"  # 实付余额：可退款
    ORG_GIFTED = "org_gifted"  # 赠送余额：先消耗、不可退
    ORG_RECEIVABLE = "org_receivable"  # 应收：后付费透支部分，月结出账
    ORG_REFUNDING = "org_refunding"  # 退款中：从实付余额冻结出来、等待审核与退回的金额
    # 平台科目
    REVENUE = "revenue"  # 营业收入：结算时从余额/应收转入
    MARKETING_EXPENSE = "marketing_expense"  # 营销费用：发放赠送余额时借记
    CLEARING_ALIPAY = "clearing_alipay"  # 待清算：支付宝在途
    CLEARING_WECHAT = "clearing_wechat"  # 待清算：微信支付在途
    CLEARING_BANK_TRANSFER = "clearing_bank_transfer"  # 待清算：对公转账在途
    CLEARING_REDEEM_CODE = "clearing_redeem_code"  # 待清算：售卖的兑换码（对渠道商收款）
    ADJUSTMENT = "adjustment"  # 手工调账的对方科目，财务按调账原因再行处理


ORG_ACCOUNTS = frozenset(
    {Account.ORG_PAID, Account.ORG_GIFTED, Account.ORG_RECEIVABLE, Account.ORG_REFUNDING}
)
CLEARING_ACCOUNTS = frozenset(
    {
        Account.CLEARING_ALIPAY,
        Account.CLEARING_WECHAT,
        Account.CLEARING_BANK_TRANSFER,
        Account.CLEARING_REDEEM_CODE,
    }
)
_SPENDABLE = frozenset({Account.ORG_PAID, Account.ORG_GIFTED, Account.ORG_RECEIVABLE})
# 贷方增加的科目：客户视角的余额 = −(借方为正的合计)
_CREDIT_NORMAL = frozenset(
    {Account.ORG_PAID, Account.ORG_GIFTED, Account.ORG_REFUNDING, Account.REVENUE}
)


class LedgerError(ValueError):
    """交易不合规（不平衡、科目与主体不匹配、金额非法）。"""


def customer_view(account: Account, raw_micros: int) -> int:
    """借方为正的金额 → 该科目自然方向的金额（余额、收入为正，应收为客户所欠）。"""
    return -raw_micros if account in _CREDIT_NORMAL else raw_micros


@dataclass(frozen=True, slots=True)
class Posting:
    account: Account
    amount_micros: int  # 借方为正、贷方为负
    customer_org_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class Transaction:
    postings: tuple[Posting, ...]

    def __post_init__(self) -> None:
        if len(self.postings) < 2:
            raise LedgerError("a transaction needs at least two postings")
        for posting in self.postings:
            if posting.amount_micros == 0:
                raise LedgerError("postings must not be zero")
            if (posting.account in ORG_ACCOUNTS) != (posting.customer_org_id is not None):
                raise LedgerError(
                    f"{posting.account}: customer org accounts need an org, platform accounts none"
                )
        if sum(p.amount_micros for p in self.postings) != 0:
            raise LedgerError("debits and credits must balance")


@dataclass(frozen=True, slots=True)
class Balances:
    """客户视角的余额。实付余额可以为负（预付费客户的流式调用超出预扣，方案 5.5）。"""

    paid_micros: int = 0
    gifted_micros: int = 0
    receivable_micros: int = 0  # 客户所欠
    refunding_micros: int = 0  # 退款审核中（已从实付余额冻结，不可消费）

    def available(self, credit_limit_micros: int) -> int:
        """还能消费多少：余额 + 授信额度 − 已透支。可以为负。"""
        return self.paid_micros + self.gifted_micros + credit_limit_micros - self.receivable_micros


def _positive(amount_micros: int) -> None:
    if amount_micros <= 0:
        raise LedgerError("amount must be positive")


def allocate(
    amount_micros: int, balances: Balances, credit_limit_micros: int
) -> dict[Account, int]:
    """消费扣减顺序：赠送余额 → 实付余额 → 授信额度。

    余额与授信都不够时照常记账（方案 5.5「流式实际消耗超预扣」）：有授信的客户记入应收
    （超出授信额度，月结一并出账），预付费客户记入实付余额使其为负，下次请求被拦截。
    """
    _positive(amount_micros)
    split: dict[Account, int] = {}
    left = amount_micros
    for account, room in (
        (Account.ORG_GIFTED, balances.gifted_micros),
        (Account.ORG_PAID, balances.paid_micros),
        (Account.ORG_RECEIVABLE, credit_limit_micros - balances.receivable_micros),
    ):
        take = min(left, max(room, 0))
        if take:
            split[account] = take
            left -= take
    if left:
        overflow = Account.ORG_RECEIVABLE if credit_limit_micros > 0 else Account.ORG_PAID
        split[overflow] = split.get(overflow, 0) + left
    return split


def consumption(customer_org_id: uuid.UUID, split: dict[Account, int]) -> Transaction:
    """按扣减明细把消费从余额/应收转入营业收入。"""
    if not split or any(a not in _SPENDABLE or v <= 0 for a, v in split.items()):
        raise LedgerError("consumption draws positive amounts from customer org accounts only")
    postings = [Posting(a, amount, customer_org_id) for a, amount in sorted(split.items())]
    # 消耗负债（实付、赠送）记借方；应收增加也记借方
    return Transaction((*postings, Posting(Account.REVENUE, -sum(split.values()))))


def top_up(customer_org_id: uuid.UUID, amount_micros: int, clearing: Account) -> Transaction:
    """真实付款入账（含售卖的兑换码）：待清算 → 实付余额。"""
    _positive(amount_micros)
    if clearing not in CLEARING_ACCOUNTS:
        raise LedgerError(f"{clearing} is not a clearing account")
    return Transaction(
        (
            Posting(clearing, amount_micros),
            Posting(Account.ORG_PAID, -amount_micros, customer_org_id),
        )
    )


def gift(customer_org_id: uuid.UUID, amount_micros: int) -> Transaction:
    """发放赠送余额（活动兑换码、初始额度、邀请奖励）：记营销费用。"""
    _positive(amount_micros)
    return Transaction(
        (
            Posting(Account.MARKETING_EXPENSE, amount_micros),
            Posting(Account.ORG_GIFTED, -amount_micros, customer_org_id),
        )
    )


def adjustment(customer_org_id: uuid.UUID, account: Account, delta_micros: int) -> Transaction:
    """手工调账：把客户视角的实付或赠送余额增减 delta。

    实付余额的对方科目是「手工调账」，赠送余额的对方科目是营销费用（ADR-0005：赠送部分记营销费用）。
    """
    if account not in (Account.ORG_PAID, Account.ORG_GIFTED):
        raise LedgerError("only paid or gifted balances can be adjusted")
    if delta_micros == 0:
        raise LedgerError("adjustment must not be zero")
    contra = Account.ADJUSTMENT if account is Account.ORG_PAID else Account.MARKETING_EXPENSE
    return Transaction(
        (
            Posting(contra, delta_micros),
            Posting(account, -delta_micros, customer_org_id),
        )
    )


def refund_freeze(customer_org_id: uuid.UUID, amount_micros: int) -> Transaction:
    """客户申请退款：从实付余额冻结到「退款中」，审核期间不能再消费这部分。"""
    _positive(amount_micros)
    return Transaction(
        (
            Posting(Account.ORG_PAID, amount_micros, customer_org_id),
            Posting(Account.ORG_REFUNDING, -amount_micros, customer_org_id),
        )
    )


def refund_release(customer_org_id: uuid.UUID, amount_micros: int) -> Transaction:
    """退款被驳回：冻结的金额回到实付余额。"""
    _positive(amount_micros)
    return Transaction(
        (
            Posting(Account.ORG_REFUNDING, amount_micros, customer_org_id),
            Posting(Account.ORG_PAID, -amount_micros, customer_org_id),
        )
    )


def refund_payout(customer_org_id: uuid.UUID, amount_micros: int, clearing: Account) -> Transaction:
    """退款批准：冻结的金额经支付渠道或对公转账退回（待清算科目贷方，即资金流出）。"""
    _positive(amount_micros)
    if clearing not in CLEARING_ACCOUNTS or clearing is Account.CLEARING_REDEEM_CODE:
        raise LedgerError(f"{clearing} is not a payout route")
    return Transaction(
        (
            Posting(Account.ORG_REFUNDING, amount_micros, customer_org_id),
            Posting(clearing, -amount_micros),
        )
    )


def statement_settle(
    customer_org_id: uuid.UUID, amount_micros: int, clearing: Account
) -> Transaction:
    """核销月结账单：客户付款（待清算借方）冲减应收。"""
    _positive(amount_micros)
    if clearing not in CLEARING_ACCOUNTS or clearing is Account.CLEARING_REDEEM_CODE:
        raise LedgerError(f"{clearing} cannot settle a statement")
    return Transaction(
        (
            Posting(clearing, amount_micros),
            Posting(Account.ORG_RECEIVABLE, -amount_micros, customer_org_id),
        )
    )
