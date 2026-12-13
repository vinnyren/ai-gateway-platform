import uuid
from datetime import UTC, date, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from gw_domain.ledger import Account, LedgerError, statement_settle
from gw_domain.statements import (
    FEN_MICROS,
    Period,
    amounts,
    due_date,
    is_overdue,
    last_closed_period,
)


def test_period_bounds_follow_beijing_time() -> None:
    p = Period.parse("2026-12")
    assert str(p) == "2026-12" and p.next == Period(2027, 1) and p.previous == Period(2026, 11)
    assert p.start.astimezone(UTC) == datetime(2026, 11, 30, 16, tzinfo=UTC)
    assert p.end.astimezone(UTC) == datetime(2026, 12, 31, 16, tzinfo=UTC)
    assert Period(2028, 2).last_day == date(2028, 2, 29)
    assert p.issue_date == date(2027, 1, 1)
    # 北京时间 1 月 1 日 00:30（UTC 12 月 31 日 16:30）时，12 月已结束
    assert last_closed_period(datetime(2026, 12, 31, 16, 30, tzinfo=UTC)) == Period(2026, 12)
    assert last_closed_period(datetime(2026, 12, 31, 15, 30, tzinfo=UTC)) == Period(2026, 11)
    for bad in ("2026-13", "2026-1", "26-01", "x"):
        with pytest.raises(ValueError):
            Period.parse(bad)


def test_amounts_floor_to_fen_and_carry_remainder() -> None:
    first = amounts(1_234_567, 0)
    assert (first.total_micros, first.amount_due_micros) == (1_234_567, 1_230_000)
    # 下一期没有新流水：零头仍不足一分，应付 0
    assert amounts(1_234_567, 1_230_000).amount_due_micros == 0
    # 新增 6000 微元后零头凑满一分
    assert amounts(1_240_567, 1_230_000).amount_due_micros == 10_000
    assert amounts(5, 100).amount_due_micros == 0


@given(st.lists(st.integers(0, 10**10), min_size=1, max_size=24))
def test_billed_total_never_exceeds_receivable(charges: list[int]) -> None:
    cumulative = billed = 0
    for charge in charges:
        cumulative += charge
        due = amounts(cumulative, billed).amount_due_micros
        assert due % FEN_MICROS == 0 and due >= 0
        billed += due
        assert 0 <= cumulative - billed < FEN_MICROS


def test_overdue() -> None:
    due = due_date(date(2027, 1, 1), 15)
    assert due == date(2027, 1, 16)
    assert not is_overdue(due, date(2027, 1, 31), 15)
    assert is_overdue(due, date(2027, 2, 1), 15)
    assert not is_overdue(due, date(2027, 2, 1), 15, waived_until=date(2027, 2, 10))
    assert is_overdue(due, date(2027, 2, 11), 15, waived_until=date(2027, 2, 10))


def test_statement_settle_posting() -> None:
    org = uuid.uuid4()
    txn = statement_settle(org, 50_000, Account.CLEARING_BANK_TRANSFER)
    assert {(p.account, p.amount_micros) for p in txn.postings} == {
        (Account.CLEARING_BANK_TRANSFER, 50_000),
        (Account.ORG_RECEIVABLE, -50_000),
    }
    with pytest.raises(LedgerError):
        statement_settle(org, 50_000, Account.CLEARING_REDEEM_CODE)
