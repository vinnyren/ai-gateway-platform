from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from gw_domain.billing import reserve_amount, snapshot_rule
from gw_domain.price_book import PriceBook
from gw_domain.pricing import PriceRule, TokenPrices, Usage, compute_amount


def _rule(input_: int, output: int, **extra: Any) -> dict[str, Any]:
    return {"currency": "CNY", "input": input_, "output": output, **extra}


SELL = PriceBook.parse(
    {
        "fx_rates": {},
        "tiers": {"standard": 1_000_000, "vip": 900_000},
        "models": {
            "chat": {"base_cost": _rule(2_000_000, 8_000_000), "ratio_ppm": 1_500_000},
            "think": {
                "base_cost": _rule(1_000_000, 2_000_000, reasoning=6_000_000),
                "ratio_ppm": 1_000_000,
            },
        },
        "channels": {},
        "exclusive": {"org-1": {"chat": _rule(1_000_000, 1_000_000)}},
    }
).sell_snapshot()


def test_snapshot_rule_matches_price_book() -> None:
    rule = snapshot_rule(SELL, "chat", "vip", "org-9")
    assert rule is not None and (rule.base.input, rule.base.output) == (2_700_000, 10_800_000)
    exclusive = snapshot_rule(SELL, "chat", "standard", "org-1")
    assert exclusive is not None and exclusive.base.output == 1_000_000
    assert snapshot_rule(SELL, "missing", "standard", "org-1") is None
    assert snapshot_rule(SELL, "chat", "gold", "org-1") is None


def test_reserve_uses_the_dearer_of_output_and_reasoning() -> None:
    think = snapshot_rule(SELL, "think", "standard", "org-9")
    assert think is not None
    # 1000 字节输入 × 1 元 + 1000 token × 6 元（推理更贵），单位：元 / 百万 token
    assert reserve_amount(think, 1000, 1000) == 1_000 + 6_000
    chat = snapshot_rule(SELL, "chat", "standard", "org-9")
    assert chat is not None
    assert reserve_amount(chat, 1000, 1000) == 3_000 + 12_000
    with pytest.raises(ValueError):
        reserve_amount(chat, -1, 0)


@given(
    input_tokens=st.integers(0, 50_000),
    output_tokens=st.integers(0, 8_000),
    reasoning_tokens=st.integers(0, 8_000),
    extra_bytes=st.integers(0, 50_000),
)
def test_reserve_never_below_actual_when_bounds_hold(
    input_tokens: int, output_tokens: int, reasoning_tokens: int, extra_bytes: int
) -> None:
    """字节数不少于输入 token、上限不少于输出与推理之和时，预扣不少于实际费用。"""
    rule = PriceRule(
        base=TokenPrices(input=3_000_000, output=12_000_000, reasoning=20_000_000),
        per_request=5,
    )
    actual = compute_amount(
        rule,
        Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
        ),
    )
    reserved = reserve_amount(rule, input_tokens + extra_bytes, output_tokens + reasoning_tokens)
    assert reserved >= actual


def test_reserve_covers_reverse_tiers_and_cache_writes() -> None:
    from gw_domain.pricing import Tier

    rule = PriceRule(
        TokenPrices(1_000_000, 1_000_000, cache_write=9_000_000),
        tiers=(Tier(100, TokenPrices(1_000_000, 1_000_000)),),
    )
    assert reserve_amount(rule, 200, 20) == 920
    assert compute_amount(rule, Usage(cache_write_tokens=100, output_tokens=20)) == 920
