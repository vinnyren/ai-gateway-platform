import pytest
from hypothesis import given
from hypothesis import strategies as st

from gw_domain.pricing import PriceRule, Tier, TokenPrices, Usage, compute_amount

# 示例：输入 3 元 / 百万 token，输出 15 元 / 百万 token
BASE = TokenPrices(input=3_000_000, output=15_000_000, cache_read=300_000)
RULE = PriceRule(
    base=BASE,
    tiers=(
        Tier(
            above_prompt_tokens=200_000,
            prices=TokenPrices(input=6_000_000, output=22_500_000),
        ),
    ),
)

token_counts = st.integers(min_value=0, max_value=2_000_000)
usages = st.builds(
    Usage,
    input_tokens=token_counts,
    cache_read_tokens=token_counts,
    cache_write_tokens=token_counts,
    output_tokens=token_counts,
    reasoning_tokens=token_counts,
)


def test_known_amount() -> None:
    # 1000 输入 × 3 元/M = 0.003 元；500 输出 × 15 元/M = 0.0075 元
    usage = Usage(input_tokens=1000, output_tokens=500)
    assert compute_amount(RULE, usage) == 3_000 + 7_500


def test_cache_read_uses_its_own_price() -> None:
    usage = Usage(cache_read_tokens=100_000)
    assert compute_amount(RULE, usage) == 30_000


def test_fallbacks_when_optional_prices_missing() -> None:
    rule = PriceRule(base=TokenPrices(input=1_000_000, output=2_000_000))
    usage = Usage(cache_write_tokens=1_000_000, reasoning_tokens=1_000_000)
    assert compute_amount(rule, usage) == 1_000_000 + 2_000_000


def test_tier_applies_strictly_above_threshold() -> None:
    at = Usage(input_tokens=200_000)
    above = Usage(input_tokens=200_001)
    assert RULE.prices_for(at) is BASE
    assert RULE.prices_for(above).input == 6_000_000


def test_rounds_up_to_whole_micro() -> None:
    rule = PriceRule(base=TokenPrices(input=1, output=1))
    assert compute_amount(rule, Usage(input_tokens=1)) == 1


def test_rejects_unsorted_tiers() -> None:
    with pytest.raises(ValueError):
        PriceRule(base=BASE, tiers=(Tier(10, BASE), Tier(5, BASE)))


def test_rejects_negative_usage() -> None:
    with pytest.raises(ValueError):
        Usage(input_tokens=-1)


@given(usages)
def test_amount_is_non_negative_and_includes_per_request(usage: Usage) -> None:
    rule = PriceRule(base=BASE, per_request=7)
    assert compute_amount(rule, usage) >= 7


@given(usages)
def test_deterministic(usage: Usage) -> None:
    assert compute_amount(RULE, usage) == compute_amount(RULE, usage)


@given(usages, st.integers(min_value=0, max_value=1_000_000))
def test_more_output_never_costs_less(usage: Usage, extra: int) -> None:
    more = Usage(
        input_tokens=usage.input_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        output_tokens=usage.output_tokens + extra,
        reasoning_tokens=usage.reasoning_tokens,
    )
    assert compute_amount(RULE, more) >= compute_amount(RULE, usage)


@given(usages)
def test_rounding_error_below_one_micro(usage: Usage) -> None:
    rule = PriceRule(base=TokenPrices(input=3, output=7))
    exact = (
        (usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens) * 3
        + (usage.output_tokens + usage.reasoning_tokens) * 7
    ) / 1_000_000
    assert 0 <= compute_amount(rule, usage) - exact < 1
