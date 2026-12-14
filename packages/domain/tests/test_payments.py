import uuid
from datetime import UTC, datetime

import pytest

from gw_domain.ledger import Account, LedgerError, refund_freeze, refund_payout, refund_release
from gw_domain.payments import (
    OrderStatus,
    PaymentError,
    can_move,
    check_move,
    from_fen,
    from_yuan,
    new_out_trade_no,
    new_redeem_code,
    normalize_redeem_code,
    redeem_code_hash,
    to_fen,
    to_yuan,
)


def test_amount_conversions() -> None:
    assert to_yuan(12_340_000) == "12.34" and to_yuan(10_000) == "0.01"
    assert from_yuan("12.34") == 12_340_000 and from_yuan("100") == 100_000_000
    assert to_fen(1_230_000) == 123 and from_fen(123) == 1_230_000
    for bad in ("1.234", "-1", "1e3", "", "abc", "1.2.3"):
        with pytest.raises(PaymentError):
            from_yuan(bad)
    for bad_amount in (0, -10_000, 12_345):
        with pytest.raises(PaymentError):
            to_fen(bad_amount)


def test_state_machine_is_one_way() -> None:
    assert can_move(OrderStatus.CREATED, OrderStatus.PAID)
    assert can_move(OrderStatus.PAID, OrderStatus.CREDITED)
    assert not can_move(OrderStatus.CREDITED, OrderStatus.PAID)
    assert not can_move(OrderStatus.CREATED, OrderStatus.CREDITED)
    with pytest.raises(PaymentError):
        check_move(OrderStatus.CLOSED, OrderStatus.PAID)


def test_trade_no_and_redeem_codes() -> None:
    no = new_out_trade_no(datetime(2026, 12, 13, tzinfo=UTC))
    assert no.startswith("GW20261213") and len(no) == 30
    code = new_redeem_code()
    assert len(normalize_redeem_code(code)) == 26 and code.count("-") == 5
    assert redeem_code_hash(code) == redeem_code_hash(code.lower().replace("-", " "))
    assert len({new_redeem_code() for _ in range(1000)}) == 1000


def test_refund_transactions() -> None:
    org = uuid.uuid4()
    freeze = refund_freeze(org, 5)
    assert {(p.account, p.amount_micros) for p in freeze.postings} == {
        (Account.ORG_PAID, 5),
        (Account.ORG_REFUNDING, -5),
    }
    assert {p.account for p in refund_release(org, 5).postings} == {
        Account.ORG_PAID,
        Account.ORG_REFUNDING,
    }
    payout = refund_payout(org, 5, Account.CLEARING_WECHAT)
    assert {(p.account, p.amount_micros) for p in payout.postings} == {
        (Account.ORG_REFUNDING, 5),
        (Account.CLEARING_WECHAT, -5),
    }
    with pytest.raises(LedgerError):
        refund_payout(org, 5, Account.CLEARING_REDEEM_CODE)
