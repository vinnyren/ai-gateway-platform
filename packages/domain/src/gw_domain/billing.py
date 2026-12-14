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
from gw_domain.pricing import PriceRule, Usage, compute_amount


def reserve_amount(rule: PriceRule, prompt_bytes: int, max_output_tokens: int) -> Micro:
    """预扣金额：输入按字节数、输出按上限，取可见输出与推理两种计价中较高者。"""
    if prompt_bytes < 0 or max_output_tokens < 0:
        raise ValueError("prompt_bytes and max_output_tokens must be non-negative")
    as_output = compute_amount(
        rule, Usage(input_tokens=prompt_bytes, output_tokens=max_output_tokens)
    )
    as_reasoning = compute_amount(
        rule, Usage(input_tokens=prompt_bytes, reasoning_tokens=max_output_tokens)
    )
    return max(as_output, as_reasoning)


def snapshot_rule(sell: dict[str, Any], model: str, tier: str, org_id: str) -> PriceRule | None:
    """在售价快照（PriceBook.sell_snapshot）里查客户组织调用该模型的售价。

    与 PriceBook.sell_rule 的口径一致：等级不存在或模型未上架时为 None，专属价优先。
    """
    tier_rules = sell.get("tiers", {}).get(tier)
    if tier_rules is None or model not in tier_rules:
        return None
    spec = sell.get("exclusive", {}).get(org_id, {}).get(model, tier_rules[model])
    return parse_rule(spec, f"snapshot.{model}").rule
