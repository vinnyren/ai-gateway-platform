import pytest

from gw_domain.catalog import (
    EXPERIMENT_GROUP,
    PUBLIC_GROUP,
    ChannelRuleError,
    ComplianceLevel,
    Provider,
    access_group,
    check_channel,
    check_token_models,
    litellm_cost_fields,
    litellm_model,
    team_groups,
)
from gw_domain.price_book import PriceBook, PriceBookError
from gw_domain.pricing import PriceRule, TokenPrices


def test_experiment_channels_must_use_prefix_and_others_must_not() -> None:
    check_channel("cpa-claude", "exp/claude-sonnet", ComplianceLevel.INTERNAL_EXPERIMENT)
    check_channel("ds-official", "deepseek-chat", ComplianceLevel.OFFICIAL)
    check_channel("coding-plan", "qwen3-coder-plus", ComplianceLevel.DOMESTIC_SUBSCRIPTION)
    with pytest.raises(ChannelRuleError):
        check_channel("cpa-claude", "claude-sonnet", ComplianceLevel.INTERNAL_EXPERIMENT)
    for level in (ComplianceLevel.OFFICIAL, ComplianceLevel.DOMESTIC_SUBSCRIPTION):
        with pytest.raises(ChannelRuleError):
            check_channel("x-1", "exp/claude-sonnet", level)


@pytest.mark.parametrize("name", ["A", "a", "-ab", "ab_c", "a" * 64, "ab c"])
def test_channel_name_format(name: str) -> None:
    with pytest.raises(ChannelRuleError):
        check_channel(name, "m", ComplianceLevel.OFFICIAL)


@pytest.mark.parametrize("model", ["", " m", "m n", "/m", "m\n"])
def test_model_name_format(model: str) -> None:
    with pytest.raises(ChannelRuleError):
        check_channel("ok-1", model, ComplianceLevel.OFFICIAL)


def test_access_groups_are_fixed_by_level() -> None:
    assert access_group(ComplianceLevel.INTERNAL_EXPERIMENT) == EXPERIMENT_GROUP
    assert access_group(ComplianceLevel.OFFICIAL) == PUBLIC_GROUP
    assert access_group(ComplianceLevel.DOMESTIC_SUBSCRIPTION) == PUBLIC_GROUP
    assert team_groups(experiment=False) == [PUBLIC_GROUP]
    assert team_groups(experiment=True) == [PUBLIC_GROUP, EXPERIMENT_GROUP]


def test_token_models() -> None:
    check_token_models(["deepseek-chat"], customer=True, experiment_access=False)
    check_token_models([], customer=True, experiment_access=False)
    check_token_models(["exp/x"], customer=False, experiment_access=True)
    with pytest.raises(ChannelRuleError):
        check_token_models(["exp/x"], customer=True, experiment_access=True)
    with pytest.raises(ChannelRuleError):
        check_token_models(["deepseek-chat", "exp/x"], customer=False, experiment_access=False)


def test_litellm_model() -> None:
    assert litellm_model(Provider.DEEPSEEK, "deepseek-chat") == "deepseek/deepseek-chat"
    assert litellm_model(Provider.OPENAI_COMPATIBLE, "claude-sonnet") == "openai/claude-sonnet"


def test_cost_fields_in_yuan_per_token() -> None:
    rule = PriceRule(base=TokenPrices(input=2_000_000, output=8_000_000))
    assert litellm_cost_fields(rule) == {
        "input_cost_per_token": 2e-6,
        "output_cost_per_token": 8e-6,
    }
    full = PriceRule(
        base=TokenPrices(
            input=3_000_000,
            output=15_000_000,
            cache_read=300_000,
            cache_write=3_750_000,
            reasoning=15_000_000,
        )
    )
    fields = litellm_cost_fields(full)
    assert fields["cache_read_input_token_cost"] == pytest.approx(3e-7)
    assert fields["cache_creation_input_token_cost"] == pytest.approx(3.75e-6)
    assert fields["output_cost_per_reasoning_token"] == pytest.approx(1.5e-5)


def test_price_book_rejects_selling_experiment_models() -> None:
    rule = {"currency": "CNY", "input": 1, "output": 1}
    with pytest.raises(PriceBookError, match="cannot be sold"):
        PriceBook.parse(
            {
                "tiers": {"standard": 1_000_000},
                "models": {"exp/claude": {"base_cost": rule, "ratio_ppm": 1_000_000}},
            }
        )
    # 实验渠道可以有成本价（内部分摊）
    book = PriceBook.parse(
        {
            "tiers": {"standard": 1_000_000},
            "channels": {"cpa-claude": {"model": "exp/claude", "cost": rule}},
        }
    )
    assert book.cost_rule("cpa-claude") is not None
