from datetime import UTC, date, datetime

import pytest

from gw_domain.plans import (
    PlanError,
    TokenLimits,
    Unit,
    Window,
    actual_units,
    estimate_units,
    parse_plan,
    spend_fields,
    window_fields,
)
from gw_domain.pricing import Usage


def _plan(**overrides: object) -> dict[str, object]:
    raw: dict[str, object] = {
        "code": "pro-month",
        "name": "专业版月包",
        "price_micros": 99_000_000,
        "duration_days": 30,
        "buckets": [
            {"models": ["chat"], "unit": "tokens", "limit": 1_000_000, "window": "rolling_5h"},
            {"models": ["*"], "unit": "micros", "limit": 50_000_000, "window": "monthly"},
        ],
    }
    raw.update(overrides)
    return raw


def test_parse_plan() -> None:
    plan = parse_plan(_plan())
    assert plan.code == "pro-month" and len(plan.buckets) == 2
    assert plan.buckets[0].covers("chat") and not plan.buckets[0].covers("other")
    assert plan.buckets[1].covers("anything")


@pytest.mark.parametrize(
    "overrides",
    [
        {"code": ""},
        {"price_micros": -1},
        {"duration_days": 0},
        {"buckets": []},
        {"buckets": [{"models": [], "unit": "tokens", "limit": 1, "window": "daily"}]},
        {"buckets": [{"models": ["a"], "unit": "yuan", "limit": 1, "window": "daily"}]},
        {"buckets": [{"models": ["a"], "unit": "tokens", "limit": 0, "window": "daily"}]},
        {"buckets": [{"models": ["a"], "unit": "tokens", "limit": 1, "window": "hourly"}]},
        {"buckets": [{"models": ["a"], "unit": "tokens", "limit": 1, "window": "daily", "x": 1}]},
        {"buckets": [{"models": ["a"], "unit": "tokens", "limit": True, "window": "daily"}]},
    ],
)
def test_parse_plan_rejects(overrides: dict[str, object]) -> None:
    with pytest.raises(PlanError):
        parse_plan(_plan(**overrides))


def test_rolling_window_fields() -> None:
    now = datetime(2026, 12, 13, 10, 7, tzinfo=UTC)
    current, fields = window_fields(Window.ROLLING_5H, now)
    slot = int(now.timestamp()) // 300
    assert current == f"r{slot}" and len(fields) == 60 and fields[-1] == f"r{slot - 59}"
    current, fields = window_fields(Window.WEEKLY_7D, now)
    assert len(fields) == 168 and current.startswith("h")


def test_calendar_windows_use_beijing_time() -> None:
    late_utc = datetime(2026, 12, 31, 17, 0, tzinfo=UTC)  # 北京时间 2027-01-01 01:00
    assert window_fields(Window.DAILY, late_utc) == ("d20270101", ("d20270101",))
    assert window_fields(Window.MONTHLY, late_utc) == ("m202701", ("m202701",))
    assert window_fields(Window.LIFETIME, late_utc) == ("all", ("all",))
    assert spend_fields(late_utc) == ("d20270101", "m202701", "all")
    assert spend_fields(date(2026, 12, 13)) == ("d20261213", "m202612", "all")
    with pytest.raises(ValueError):
        window_fields(Window.DAILY, datetime(2026, 1, 1))


def test_units() -> None:
    usage = Usage(input_tokens=10, cache_read_tokens=5, output_tokens=7, reasoning_tokens=3)
    assert estimate_units(Unit.TOKENS, reserve_micros=9, prompt_bytes=100, max_output=50) == 150
    assert estimate_units(Unit.MICROS, reserve_micros=9, prompt_bytes=100, max_output=50) == 9
    assert estimate_units(Unit.REQUESTS, reserve_micros=9, prompt_bytes=100, max_output=50) == 1
    assert actual_units(Unit.TOKENS, list_micros=42, usage=usage) == 25
    assert actual_units(Unit.MICROS, list_micros=42, usage=usage) == 42
    assert actual_units(Unit.REQUESTS, list_micros=42, usage=usage) == 1


def test_token_limits() -> None:
    assert not TokenLimits().any and TokenLimits(daily=1).any
    with pytest.raises(PlanError):
        TokenLimits(monthly=0)
