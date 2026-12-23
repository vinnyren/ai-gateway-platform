import pytest

from gw_domain.points import PointPolicy


def test_point_policy_uses_one_final_rounding() -> None:
    policy = PointPolicy.parse({"contract_ppm": 900000, "period_ppm": 800000, "group_ppm": 950000})
    value = policy.convert(5000)
    assert (value.exact, value.charged, value.residue, value.micros) == (
        "0.342",
        "0.34",
        "0.002",
        3400,
    )
    assert policy.convert(0).charged == "0.00"
    assert PointPolicy.parse({}).convert(50).charged == "0.01"
    assert PointPolicy.parse({"rounding": "up"}).convert(1).residue == "-0.0099"
    assert PointPolicy.parse({"points_per_yuan": 150}).convert(1000000).charged == "150.00"


@pytest.mark.parametrize(
    "bad",
    [
        {"points_per_yuan": False},
        {"contract_ppm": 1.5},
        {"period_ppm": 0},
        {"rounding": "truncate"},
        {"fee": 10},
        {"a": None},
        None,
        [],
        {"group_ppm": 5_000_000, "period_ppm": 3_000_000},
    ],
)
def test_bad_policy_is_not_published(bad: object) -> None:
    with pytest.raises(ValueError):
        PointPolicy.parse(bad)


def test_rule_specificity_wrapped_window_exclusive_limit_and_stop() -> None:
    from datetime import UTC, datetime

    policy = PointPolicy.parse(
        {
            "rules": [
                {"stage": "channel", "model": "*", "ppm": 100000, "priority": 100},
                {"stage": "channel", "model": "chat-*", "ppm": 110000},
                {"stage": "channel", "model": "chat-a", "ppm": 700000, "priority": 1},
                {
                    "stage": "channel",
                    "model": "chat-a",
                    "channel": "a",
                    "ppm": 900000,
                    "priority": 2,
                },
                {"stage": "period", "start": 22, "end": 9, "ppm": 800000},
                {"stage": "group", "group": "vip", "ppm": 950000},
                {"stage": "volume", "minimum": 1500, "maximum": 2000, "ppm": 500000, "stop": True},
                {"stage": "plan", "ppm": 750000},
            ]
        }
    )
    at = datetime(2026, 10, 5, 0, tzinfo=UTC)
    hit = policy.convert(5000, model="chat-a", channel="a", group="vip", at=at, tokens=1500)
    assert (hit.exact, hit.charged, hit.matched_rules) == ("0.171", "0.17", (4, 5, 6, 7))
    boundary = policy.convert(
        5000, model="chat-a", channel="a", group="vip", at=at.replace(hour=1), tokens=2000
    )
    assert boundary.matched_rules == (4, 6, 8)
    other = policy.convert(5000, model="chat-b", at=at)
    assert other.matched_rules == (2, 5, 8) and other.bounded and other.exact == "0.05"


@pytest.mark.parametrize(
    "rule",
    [
        {"stage": "wrong", "ppm": 1},
        {"stage": "channel", "ppm": False},
        {"stage": "group", "ppm": 100000, "model": "x*y"},
        {"stage": "volume", "ppm": 100000, "minimum": 12, "maximum": 12},
        {"stage": "period", "ppm": 100000, "start": 0, "end": 0},
        {"stage": "channel", "ppm": 100000, "unknown": 1},
    ],
)
def test_invalid_conditional_rule(rule: object) -> None:
    with pytest.raises(ValueError):
        PointPolicy.parse({"rules": [rule]})


def test_failure_policy_rounding_and_cache() -> None:
    from gw_domain.pricing import BillingPolicy, PriceRule, TokenPrices, Usage

    rule = PriceRule(TokenPrices(500000, 2000000, cache_read=100000))
    usage = Usage(input_tokens=1, cache_read_tokens=1)
    assert BillingPolicy("nearest").amount(rule, usage, True) == 1
    assert BillingPolicy("down").amount(rule, usage, True) == 0
    assert BillingPolicy().amount(rule, usage, False) == 1
    assert BillingPolicy(failure="with_output").amount(rule, usage, False) == 0
    assert BillingPolicy(failure="with_output").amount(rule, Usage(reasoning_tokens=1), False) == 2
    assert BillingPolicy(failure="waive").amount(rule, Usage(output_tokens=1), False) == 0
