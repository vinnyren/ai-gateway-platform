from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from gw_domain.price_book import PriceBook, PriceBookError, parse_rule, rule_to_spec
from gw_domain.pricing import Usage, compute_amount


def _rule(input_: Any, output: Any, currency: str = "CNY", **extra: Any) -> dict[str, Any]:
    return {"currency": currency, "input": input_, "output": output, **extra}


def _book(**overrides: Any) -> dict[str, Any]:
    content: dict[str, Any] = {
        "fx_rates": {"USD": 7_100_000},
        "tiers": {"standard": 1_000_000, "vip": 900_000},
        "models": {
            "chat-cn": {"base_cost": _rule(2_000_000, 8_000_000), "ratio_ppm": 1_500_000},
            "chat-us": {
                "base_cost": _rule(
                    3_000_000,
                    15_000_000,
                    "USD",
                    cache_read=300_000,
                    tiers=[{"when_input_tokens_gt": 200_000, "input": 6_000_000, "output": 0}],
                ),
                "ratio_ppm": 1_000_000,
            },
        },
        "channels": {
            "chan-a": {"model": "chat-us", "cost": _rule(2_500_000, 12_000_000, "USD")},
            "chan-internal": {"model": "lab-only", "cost": _rule(1, 1)},
        },
        "exclusive": {"org-1": {"chat-cn": _rule(2_100_000, 8_400_000)}},
    }
    content.update(overrides)
    return content


def test_sell_price_is_base_times_fx_times_ratios() -> None:
    book = PriceBook.parse(_book())
    standard = book.sell_rule("chat-cn", "standard")
    assert standard is not None
    assert (standard.base.input, standard.base.output) == (3_000_000, 12_000_000)
    vip = book.sell_rule("chat-cn", "vip")
    assert vip is not None
    assert (vip.base.input, vip.base.output) == (2_700_000, 10_800_000)

    # 3 美元 × 7.1 = 21.3 元，分档与缓存读价一并折算，未给的价格仍回落
    us = book.sell_rule("chat-us", "standard")
    assert us is not None
    assert (us.base.input, us.base.output, us.base.cache_read) == (
        21_300_000,
        106_500_000,
        2_130_000,
    )
    assert us.base.cache_write is None
    assert us.tiers[0].prices.input == 42_600_000 and us.tiers[0].above_prompt_tokens == 200_000


def test_exclusive_price_overrides_whole_row() -> None:
    book = PriceBook.parse(_book())
    rule = book.sell_rule("chat-cn", "vip", "org-1")
    assert rule is not None and (rule.base.input, rule.base.output) == (2_100_000, 8_400_000)
    # 其他客户组织、其他模型不受影响
    other = book.sell_rule("chat-cn", "vip", "org-2")
    assert other is not None and other.base.input == 2_700_000


def test_unknown_model_or_tier_is_not_sellable() -> None:
    book = PriceBook.parse(_book())
    assert book.sell_rule("lab-only", "standard") is None
    assert book.sell_rule("chat-cn", "gold") is None


def test_channel_cost_converts_currency() -> None:
    book = PriceBook.parse(_book())
    cost = book.cost_rule("chan-a")
    assert cost is not None and (cost.base.input, cost.base.output) == (17_750_000, 85_200_000)
    assert book.cost_rule("chan-missing") is None


def test_rounding_never_undercharges() -> None:
    # 1 微元/百万 token × 0.9 → 向上取整为 1，而不是 0
    book = PriceBook.parse(
        _book(models={"m": {"base_cost": _rule(1, 1), "ratio_ppm": 1_000_000}}, exclusive={})
    )
    vip = book.sell_rule("m", "vip")
    assert vip is not None and vip.base.input == 1


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"tiers": {"vip": 900_000}}, "standard"),
        ({"tiers": {"standard": 0}}, "positive"),
        ({"fx_rates": {"CNY": 1_000_000}}, "CNY"),
        ({"models": {"m": {"base_cost": _rule(1, 1, "EUR"), "ratio_ppm": 1}}}, "fx rate"),
        ({"models": {"m": {"base_cost": _rule(1, 1), "ratio_ppm": 1, "x": 1}}}, "only"),
        ({"models": {"m": {"base_cost": _rule(-1, 1), "ratio_ppm": 1}}}, "non-negative"),
        ({"models": {"m": {"base_cost": _rule(True, 1), "ratio_ppm": 1}}}, "integer"),
        ({"models": {"m": {"base_cost": _rule(1.5, 1), "ratio_ppm": 1}}}, "integer"),
        ({"exclusive": {"org-1": {"chat-cn": _rule(1, 1, "USD")}}}, "CNY"),
        ({"exclusive": {"org-1": {"lab-only": _rule(1, 1)}}}, "not in models"),
        ({"channels": {"c": {"model": "", "cost": _rule(1, 1)}}}, "model"),
        ({"surprise": {}}, "unknown"),
    ],
)
def test_invalid_books_are_rejected(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(PriceBookError, match=message):
        PriceBook.parse(_book(**overrides))


def test_rule_rejects_unordered_tiers_and_unknown_fields() -> None:
    tiers = [
        {"when_input_tokens_gt": 2, "input": 1, "output": 1},
        {"when_input_tokens_gt": 1, "input": 1, "output": 1},
    ]
    with pytest.raises(PriceBookError, match="increasing"):
        parse_rule(_rule(1, 1, tiers=tiers))
    with pytest.raises(PriceBookError, match="unknown"):
        parse_rule(_rule(1, 1, discount=5))
    with pytest.raises(PriceBookError, match="unit"):
        parse_rule(_rule(1, 1, unit="per_call"))


prices = st.integers(min_value=0, max_value=10**9)
optional = st.none() | prices


@given(
    st.builds(
        lambda i, o, cr, cw, r, per: _rule(
            i,
            o,
            cache_read=cr,
            cache_write=cw,
            reasoning=r,
            per_request=per,
            tiers=[{"when_input_tokens_gt": 1000, "input": i + 1, "output": o}],
        ),
        prices,
        prices,
        optional,
        optional,
        optional,
        prices,
    )
)
def test_rule_spec_round_trips(spec: dict[str, Any]) -> None:
    parsed = parse_rule(spec)
    assert parse_rule(rule_to_spec(parsed.rule)).rule == parsed.rule


def test_snapshot_rules_bill_like_the_book() -> None:
    book = PriceBook.parse(_book())
    snapshot = book.sell_snapshot()
    usage = Usage(input_tokens=300_000, cache_read_tokens=1_000, output_tokens=2_000)
    for tier in ("standard", "vip"):
        direct = book.sell_rule("chat-us", tier)
        assert direct is not None
        from_snapshot = parse_rule(snapshot["tiers"][tier]["chat-us"]).rule
        assert compute_amount(from_snapshot, usage) == compute_amount(direct, usage)
    assert set(snapshot["exclusive"]) == {"org-1"}
    assert "lab-only" not in snapshot["tiers"]["standard"]
