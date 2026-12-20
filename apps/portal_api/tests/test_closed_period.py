from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from gw_domain.points import PointPolicy, PointRule
from portal_api.point_replay import compare_hours
from portal_api.supplier import SupplierPolicy, SupplierSample, adjust, fresh_quote


def test_overnight_rate_compounds_at_business_boundaries() -> None:
    rates = PointPolicy(
        rules=(
            PointRule(stage="period", ppm=1500000, start=22, end=7),
            PointRule(stage="plan", ppm=800000),
        )
    )
    replay = compare_hours(
        rates, 10000, "text", "east", "standard", 64, datetime(2026, 12, 31, 17, tzinfo=UTC)
    )
    assert [q.hour for q in replay.hours] == list(range(24))
    for item in replay.hours:
        peak = item.hour >= 22 or item.hour < 7
        assert item.matched_rules == ((1, 2) if peak else (2,))
        assert item.charged == ("1.20" if peak else "0.80")
        assert Decimal(item.reserve) >= Decimal(item.charged)
    for second in (-1, 0):
        # 06:59:59 vs 07:00:00 Beijing on New Year's Day.
        at = datetime(2026, 12, 31, 23, tzinfo=UTC) + timedelta(seconds=second)
        q = rates.convert(10000, model="text", channel="east", group="standard", at=at, tokens=64)
        assert q.charged == replay.hours[7 + second].charged


def test_supplier_expiry_and_recovery() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    p = SupplierPolicy(quote_minutes=60, adaptive=True)
    assert fresh_quote(p, now - timedelta(minutes=59, seconds=59), now)
    assert not fresh_quote(p, now - timedelta(hours=1), now)
    assert not fresh_quote(p, now + timedelta(seconds=1), now)
    assert not fresh_quote(p, None, now)
    with pytest.raises(ValidationError):
        SupplierPolicy(quote_minutes=0)
    assert adjust(p, SupplierSample(allowance=12, remaining=0), 0, 0).factor == 0
    assert adjust(p, SupplierSample(allowance=12, remaining=1), 0, 0).factor == 50
    assert adjust(p, SupplierSample(allowance=12, remaining=12), 0, 0).factor == 100
