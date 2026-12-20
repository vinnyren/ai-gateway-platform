"""预扣估算（方案 5.5）：在调用发出前给出一个「不会少于实际费用」的预扣金额。

上界的取法：
- 输入：请求正文的 UTF-8 字节数。字节级 BPE 的每个 token 至少对应一个字节，
  所以字节数不小于输入 token 数（中文约为 token 数的 2～3 倍，偏保守）
- 输出：请求里的 max_tokens，没有时用网关配置的默认上限；可见输出与推理按两者中较贵的单价算

估算并非严格上界（图片按 URL 引用、超出默认上限的推理输出），超出部分结算时照常记账。
"""

from typing import Any

from gw_domain.money import Micro
from gw_domain.price_book import parse_rule
from gw_domain.pricing import PriceRule, TokenPrices, Usage, compute_amount


def reserve_amount(rule: PriceRule, prompt_bytes: int, max_output_tokens: int) -> Micro:
    """预扣金额：输入按字节数、输出按上限，取可见输出与推理两种计价中较高者。"""
    if prompt_bytes < 0 or max_output_tokens < 0:
        raise ValueError("prompt_bytes and max_output_tokens must be non-negative")
    # 命中缓存写入或从高价阶梯进入低价阶梯时，只看估算长度所在档会少扣。
    # 在每个可能命中的区间取其最大输入长度，再按本档最高输入和输出价取上界。
    candidates = []
    for length in [
        prompt_bytes,
        *(t.above_prompt_tokens for t in rule.tiers if 0 <= t.above_prompt_tokens < prompt_bytes),
    ]:
        prices = rule.prices_for(Usage(input_tokens=length))
        peak = max(prices.input, prices.cache_read or 0, prices.cache_write or 0)
        output = max(prices.output, prices.reasoning or 0)
        bound = PriceRule(TokenPrices(peak, output), per_request=rule.per_request)
        candidates.append(
            compute_amount(bound, Usage(input_tokens=length, output_tokens=max_output_tokens))
        )
    return max(candidates)


def snapshot_rule(sell: dict[str, Any], model: str, tier: str, org_id: str) -> PriceRule | None:
    """在售价快照（PriceBook.sell_snapshot）里查客户组织调用该模型的售价。

    与 PriceBook.sell_rule 的口径一致：等级不存在或模型未上架时为 None，专属价优先。
    """
    tier_rules = sell.get("tiers", {}).get(tier)
    if tier_rules is None or model not in tier_rules:
        return None
    spec = sell.get("exclusive", {}).get(org_id, {}).get(model, tier_rules[model])
    return parse_rule(spec, f"snapshot.{model}").rule
