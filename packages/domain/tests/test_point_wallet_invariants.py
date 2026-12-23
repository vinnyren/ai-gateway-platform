from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from gw_domain.point_wallet import Batch, Entry, WalletError, allocate, value

NOW = datetime(2026, 12, 1, tzinfo=UTC)
PAID = Batch("p", "paid", "points", 300, 300, 20000, NOW, None, ["*"], 150, 1)


@given(rate=st.integers(1, 10000), left=st.integers(1, 1000000), right=st.integers(1, 1000000))
def test_partial_refunds_never_profit_from_rounding(rate: int, left: int, right: int) -> None:
    batch = replace(
        PAID,
        quantity=left + right,
        remaining=left + right,
        rate=rate,
        price_micros=value(left + right, rate),
    )
    first = batch.refund(left)
    second = replace(batch, remaining=right).refund(right)
    assert first + second == batch.price_micros == batch.refund(left + right)


def test_token_grants_are_whole_call_and_scoped_to_model_and_period() -> None:
    plan = replace(
        PAID,
        id="plan",
        source="plan",
        unit="tokens",
        models=["model-a"],
        expires=NOW + timedelta(days=30),
    )

    def debit(model: str, tokens: int, at: datetime = NOW) -> list[Entry]:
        return allocate([PAID, plan], at, model, tokens, 50)

    assert debit("model-a", 300) == [Entry("plan", -300, 50)]
    assert debit("model-a", 301) == [Entry("p", -50, 50)]
    assert debit("model-b", 1) == [Entry("p", -50, 50)]
    assert debit("model-a", 1, NOW + timedelta(days=30)) == [Entry("p", -50, 50)]


def test_penny_refunds_with_less_than_one_micro_yuan_are_rejected() -> None:
    batch = replace(PAID, quantity=100, remaining=100, price_micros=1, rate=1000000)
    with pytest.raises(WalletError, match="不足"):
        batch.refund(1)
    assert batch.refund(100) == 1
