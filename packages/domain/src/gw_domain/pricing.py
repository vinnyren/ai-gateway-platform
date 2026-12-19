"""按用量计算金额。

价目规则是结构化的（ADR-0013）：各类 token 的单价，按提示长度分档，加按次费用。
单价单位为「微元 / 百万 token」。同一份规则既可表达渠道成本价，也可表达模型售价。
"""

from dataclasses import dataclass, field
from typing import Literal

from gw_domain.money import Micro, ceil_div

TOKENS_PER_PRICE_UNIT = 1_000_000


@dataclass(frozen=True, slots=True)
class Usage:
    """一次调用的用量。各字段互不重叠：由适配器把各上游的 usage 归一化为此形状。

    - input_tokens：未命中缓存的输入 token
    - cache_read_tokens / cache_write_tokens：缓存读取 / 写入的输入 token
    - output_tokens：可见输出 token，不含推理 token
    - reasoning_tokens：推理（思考）token
    """

    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    def __post_init__(self) -> None:
        for name in (
            "input_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "output_tokens",
            "reasoning_tokens",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be non-negative")

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.output_tokens + self.reasoning_tokens

    @property
    def prompt_tokens(self) -> int:
        """用于选择分档的提示长度：全部输入 token 之和。"""
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens


@dataclass(frozen=True, slots=True)
class TokenPrices:
    """一组单价，单位：微元 / 百万 token。

    cache_read / cache_write / reasoning 为 None 时分别回落到 input / input / output。
    """

    input: int
    output: int
    cache_read: int | None = None
    cache_write: int | None = None
    reasoning: int | None = None

    def __post_init__(self) -> None:
        for value in (self.input, self.output, self.cache_read, self.cache_write, self.reasoning):
            if value is not None and value < 0:
                raise ValueError("prices must be non-negative")


@dataclass(frozen=True, slots=True)
class Tier:
    """当提示长度严格大于 above_prompt_tokens 时，用 prices 替换基础单价。"""

    above_prompt_tokens: int
    prices: TokenPrices


@dataclass(frozen=True, slots=True)
class PriceRule:
    """一条价目规则。"""

    base: TokenPrices
    tiers: tuple[Tier, ...] = field(default=())
    per_request: int = 0

    def __post_init__(self) -> None:
        if self.per_request < 0:
            raise ValueError("per_request must be non-negative")
        thresholds = [t.above_prompt_tokens for t in self.tiers]
        if thresholds != sorted(set(thresholds)):
            raise ValueError("tiers must have strictly increasing thresholds")

    def prices_for(self, usage: Usage) -> TokenPrices:
        """返回该用量适用的单价：命中的最高分档，否则基础单价。"""
        selected = self.base
        for tier in self.tiers:
            if usage.prompt_tokens > tier.above_prompt_tokens:
                selected = tier.prices
        return selected


@dataclass(frozen=True, slots=True)
class BillingPolicy:
    """现金账以 1 微元为单位。只允许将预扣的上界向下调整。"""

    rounding: Literal["up", "nearest", "down"] = "up"
    failure: Literal["usage", "waive", "with_output"] = "usage"

    def __post_init__(self) -> None:
        if self.rounding not in ("up", "nearest", "down") or self.failure not in (
            "usage",
            "waive",
            "with_output",
        ):
            raise ValueError("invalid billing policy")

    def waived(self, usage: Usage, succeeded: bool) -> bool:
        return not succeeded and (
            self.failure == "waive"
            or (
                self.failure == "with_output"
                and not (usage.output_tokens or usage.reasoning_tokens)
            )
        )

    def amount(self, rule: PriceRule, usage: Usage, succeeded: bool) -> int:
        return (
            0
            if self.waived(usage, succeeded)
            else compute_amount(rule, usage, rounding=self.rounding)
        )


def compute_amount(
    rule: PriceRule, usage: Usage, *, rounding: Literal["up", "nearest", "down"] = "up"
) -> Micro:
    """按价目规则计算一次调用的金额。

    先以「微元 × token」为单位精确累加，最后按版本舍入一次。预扣和渠道成本默认向上取整。
    """
    p = rule.prices_for(usage)
    cache_read = p.input if p.cache_read is None else p.cache_read
    cache_write = p.input if p.cache_write is None else p.cache_write
    reasoning = p.output if p.reasoning is None else p.reasoning

    scaled = (
        usage.input_tokens * p.input
        + usage.cache_read_tokens * cache_read
        + usage.cache_write_tokens * cache_write
        + usage.output_tokens * p.output
        + usage.reasoning_tokens * reasoning
    )
    if rounding == "up":
        return Micro(ceil_div(scaled, TOKENS_PER_PRICE_UNIT) + rule.per_request)
    bias = TOKENS_PER_PRICE_UNIT // 2 if rounding == "nearest" else 0
    return Micro((scaled + bias) // TOKENS_PER_PRICE_UNIT + rule.per_request)
