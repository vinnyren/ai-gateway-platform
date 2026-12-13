import uuid

import pytest

from gw_domain.ledger import (
    Account,
    Balances,
    LedgerError,
    Posting,
    Transaction,
    adjustment,
    allocate,
    consumption,
    customer_view,
    gift,
    top_up,
)

ORG = uuid.UUID(int=1)


def _total(txn: Transaction) -> int:
    return sum(p.amount_micros for p in txn.postings)


def test_transaction_must_balance() -> None:
    with pytest.raises(LedgerError, match="balance"):
        Transaction(
            (Posting(Account.REVENUE, -5), Posting(Account.ORG_PAID, 4, ORG)),
        )


def test_transaction_needs_two_nonzero_postings() -> None:
    with pytest.raises(LedgerError, match="two"):
        Transaction((Posting(Account.REVENUE, 0),))
    with pytest.raises(LedgerError, match="zero"):
        Transaction((Posting(Account.REVENUE, 0), Posting(Account.ADJUSTMENT, 0)))


def test_org_accounts_need_an_org_and_platform_accounts_none() -> None:
    with pytest.raises(LedgerError, match="org"):
        Transaction((Posting(Account.ORG_PAID, 5), Posting(Account.REVENUE, -5)))
    with pytest.raises(LedgerError, match="org"):
        Transaction((Posting(Account.ORG_PAID, 5, ORG), Posting(Account.REVENUE, -5, ORG)))


def test_top_up_credits_paid_balance_from_clearing() -> None:
    txn = top_up(ORG, 100, Account.CLEARING_ALIPAY)
    assert txn.postings == (
        Posting(Account.CLEARING_ALIPAY, 100),
        Posting(Account.ORG_PAID, -100, ORG),
    )
    with pytest.raises(LedgerError, match="clearing"):
        top_up(ORG, 100, Account.REVENUE)
    with pytest.raises(LedgerError, match="positive"):
        top_up(ORG, 0, Account.CLEARING_ALIPAY)


def test_gift_is_marketing_expense() -> None:
    txn = gift(ORG, 30)
    assert txn.postings == (
        Posting(Account.MARKETING_EXPENSE, 30),
        Posting(Account.ORG_GIFTED, -30, ORG),
    )


def test_adjustment_contra_accounts() -> None:
    assert adjustment(ORG, Account.ORG_PAID, -7).postings == (
        Posting(Account.ADJUSTMENT, -7),
        Posting(Account.ORG_PAID, 7, ORG),
    )
    assert adjustment(ORG, Account.ORG_GIFTED, 7).postings[0] == Posting(
        Account.MARKETING_EXPENSE, 7
    )
    with pytest.raises(LedgerError):
        adjustment(ORG, Account.ORG_RECEIVABLE, 7)
    with pytest.raises(LedgerError):
        adjustment(ORG, Account.ORG_PAID, 0)


def test_customer_view_signs() -> None:
    assert customer_view(Account.ORG_PAID, -100) == 100
    assert customer_view(Account.ORG_GIFTED, -100) == 100
    assert customer_view(Account.REVENUE, -100) == 100
    assert customer_view(Account.ORG_RECEIVABLE, 100) == 100


@pytest.mark.parametrize(
    ("amount", "balances", "credit", "expected"),
    [
        # 赠送先扣
        (30, Balances(100, 50, 0), 0, {Account.ORG_GIFTED: 30}),
        # 赠送不够再扣实付
        (80, Balances(100, 50, 0), 0, {Account.ORG_GIFTED: 50, Account.ORG_PAID: 30}),
        # 余额不够再用授信
        (
            200,
            Balances(100, 50, 0),
            100,
            {Account.ORG_GIFTED: 50, Account.ORG_PAID: 100, Account.ORG_RECEIVABLE: 50},
        ),
        # 预付费超出：实付余额变负
        (200, Balances(100, 50, 0), 0, {Account.ORG_GIFTED: 50, Account.ORG_PAID: 150}),
        # 后付费超出授信：照常记入应收
        (300, Balances(0, 0, 80), 100, {Account.ORG_RECEIVABLE: 300}),
        # 已为负的余额不再参与扣减
        (10, Balances(-5, 0, 0), 0, {Account.ORG_PAID: 10}),
    ],
)
def test_allocate_order(
    amount: int, balances: Balances, credit: int, expected: dict[Account, int]
) -> None:
    split = allocate(amount, balances, credit)
    assert split == expected
    assert sum(split.values()) == amount


def test_consumption_moves_split_to_revenue() -> None:
    txn = consumption(ORG, {Account.ORG_PAID: 30, Account.ORG_GIFTED: 20})
    assert _total(txn) == 0
    assert Posting(Account.REVENUE, -50) in txn.postings
    with pytest.raises(LedgerError):
        consumption(ORG, {Account.REVENUE: 5})
    with pytest.raises(LedgerError):
        consumption(ORG, {})


def test_available() -> None:
    assert Balances(100, 50, 30).available(100) == 220
    assert Balances(-10, 0, 0).available(0) == -10
