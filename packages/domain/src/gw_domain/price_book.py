"""价目表（方案 5.6，ADR-0008 / ADR-0010 / ADR-0013）。

一个价目表版本是一份不可变的结构化 JSON，完全决定该版本下的一切金额：

    {
      "fx_rates": {"USD": 7100000},                 # 1 单位外币 = 多少微元
      "tiers":    {"standard": 1000000, "vip": 900000},   # 价格等级倍率，百万分比
      "models":   {"<模型>": {"base_cost": <规则>, "ratio_ppm": 1500000}},
      "channels": {"<渠道>": {"model": "<模型>", "cost": <规则>}},
      "exclusive": {"<客户组织 id>": {"<模型>": <规则，必须是人民币>}}
    }

规则（ADR-0013）：

    {"currency": "CNY", "input": 3000000, "output": 15000000,
     "cache_read": null, "cache_write": null, "reasoning": null,
     "tiers": [{"when_input_tokens_gt": 200000, "input": 6000000, "output": 22500000}],
     "per_request": 0}

单价单位是「该币种的百万分之一 / 百万 token」，人民币时即「微元 / 百万 token」；
`when_input_tokens_gt` 比较的是全部输入 token（含缓存读写）。

售价(模型, 等级, 客户组织) = 专属价，若存在；
                         否则 基准成本价 × 汇率 × 模型倍率 × 等级倍率，逐个单价一次向上取整到微元。
成本价(渠道)             = 渠道成本价 × 汇率，同样一次向上取整。

把汇率、等级倍率与专属价都放进同一个版本，是为了让每笔结算只引用一个版本号就能复算。
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from gw_domain.catalog import EXPERIMENT_PREFIX, is_experiment_model
from gw_domain.money import ceil_div
from gw_domain.points import PointPolicy
from gw_domain.pricing import BillingPolicy, PriceRule, Tier, TokenPrices

PPM = 1_000_000
CNY = "CNY"
DEFAULT_TIER = "standard"
_PRICE_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning")
_OPTIONAL_FIELDS = ("cache_read", "cache_write", "reasoning")


class PriceBookError(ValueError):
    """价目表内容不合法。"""


def _int(value: Any, where: str, *, positive: bool = False) -> int:
    # bool 是 int 的子类，JSON 里的 true 不能当价格
    if not isinstance(value, int) or isinstance(value, bool):
        raise PriceBookError(f"{where} must be an integer")
    if value < 0 or (positive and value == 0):
        raise PriceBookError(f"{where} must be {'positive' if positive else 'non-negative'}")
    return value


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PriceBookError(f"{where} must be an object")
    for key in value:
        if not isinstance(key, str) or not key:
            raise PriceBookError(f"{where} keys must be non-empty strings")
    return value


def _prices(raw: Mapping[str, Any], where: str) -> TokenPrices:
    extra = set(raw) - {*_PRICE_FIELDS, "when_input_tokens_gt"}
    if extra:
        raise PriceBookError(f"{where}: unknown fields {sorted(extra)}")
    values = {
        name: None if raw.get(name) is None else _int(raw[name], f"{where}.{name}")
        for name in _OPTIONAL_FIELDS
    }
    return TokenPrices(
        input=_int(raw.get("input"), f"{where}.input"),
        output=_int(raw.get("output"), f"{where}.output"),
        **values,
    )


@dataclass(frozen=True, slots=True)
class Rule:
    """一条带币种的价目规则。"""

    currency: str
    rule: PriceRule


def parse_rule(raw: Any, where: str = "rule") -> Rule:
    spec = _mapping(raw, where)
    extra = set(spec) - {*_PRICE_FIELDS, "currency", "tiers", "per_request", "unit"}
    if extra:
        raise PriceBookError(f"{where}: unknown fields {sorted(extra)}")
    if spec.get("unit", "per_1m_tokens") != "per_1m_tokens":
        raise PriceBookError(f"{where}.unit must be per_1m_tokens")
    currency = spec.get("currency")
    if not isinstance(currency, str) or not currency.isupper() or len(currency) != 3:
        raise PriceBookError(f"{where}.currency must be an ISO 4217 code")
    raw_tiers = spec.get("tiers", [])
    if not isinstance(raw_tiers, list):
        raise PriceBookError(f"{where}.tiers must be a list")
    tiers = tuple(
        Tier(
            above_prompt_tokens=_int(
                _mapping(t, f"{where}.tiers[{i}]").get("when_input_tokens_gt"),
                f"{where}.tiers[{i}].when_input_tokens_gt",
            ),
            prices=_prices(t, f"{where}.tiers[{i}]"),
        )
        for i, t in enumerate(raw_tiers)
    )
    try:
        rule = PriceRule(
            base=_prices({k: v for k, v in spec.items() if k in _PRICE_FIELDS}, where),
            tiers=tiers,
            per_request=_int(spec.get("per_request", 0), f"{where}.per_request"),
        )
    except ValueError as exc:
        raise PriceBookError(f"{where}: {exc}") from exc
    return Rule(currency=currency, rule=rule)


def _prices_spec(p: TokenPrices) -> dict[str, int | None]:
    return {name: getattr(p, name) for name in _PRICE_FIELDS}


def rule_to_spec(rule: PriceRule, currency: str = CNY) -> dict[str, Any]:
    """规则的规范 JSON 形式；parse_rule(rule_to_spec(r)) 还原出同一条规则。"""
    return {
        "currency": currency,
        **_prices_spec(rule.base),
        "tiers": [
            {"when_input_tokens_gt": t.above_prompt_tokens, **_prices_spec(t.prices)}
            for t in rule.tiers
        ],
        "per_request": rule.per_request,
    }


def _scale(rule: PriceRule, numerator: int, denominator: int) -> PriceRule:
    """每个单价乘以 numerator / denominator，逐个向上取整，不会少收。"""

    def one(value: int | None) -> int | None:
        return None if value is None else ceil_div(value * numerator, denominator)

    def prices(p: TokenPrices) -> TokenPrices:
        return TokenPrices(
            input=ceil_div(p.input * numerator, denominator),
            output=ceil_div(p.output * numerator, denominator),
            cache_read=one(p.cache_read),
            cache_write=one(p.cache_write),
            reasoning=one(p.reasoning),
        )

    return PriceRule(
        base=prices(rule.base),
        tiers=tuple(Tier(t.above_prompt_tokens, prices(t.prices)) for t in rule.tiers),
        per_request=ceil_div(rule.per_request * numerator, denominator),
    )


@dataclass(frozen=True, slots=True)
class ModelEntry:
    base_cost: Rule
    ratio_ppm: int


@dataclass(frozen=True, slots=True)
class ChannelEntry:
    model: str
    cost: Rule


@dataclass(frozen=True, slots=True)
class PriceBook:
    """一个价目表版本的已校验形式。"""

    fx_rates: Mapping[str, int]
    tiers: Mapping[str, int]
    models: Mapping[str, ModelEntry]
    channels: Mapping[str, ChannelEntry]
    exclusive: Mapping[str, Mapping[str, PriceRule]]
    points: PointPolicy = field(default_factory=PointPolicy)
    billing: BillingPolicy = field(default_factory=BillingPolicy)

    @classmethod
    def parse(cls, content: Any) -> "PriceBook":
        top = _mapping(content, "price book")
        extra = set(top) - {
            "fx_rates",
            "tiers",
            "models",
            "channels",
            "exclusive",
            "points",
            "billing",
        }
        if extra:
            raise PriceBookError(f"unknown top-level fields {sorted(extra)}")
        fx = {
            c: _int(r, f"fx_rates.{c}", positive=True)
            for c, r in _mapping(top.get("fx_rates", {}), "fx_rates").items()
        }
        if CNY in fx:
            raise PriceBookError("fx_rates must not list CNY")
        tiers = {
            t: _int(r, f"tiers.{t}", positive=True)
            for t, r in _mapping(top.get("tiers", {}), "tiers").items()
        }
        if DEFAULT_TIER not in tiers:
            raise PriceBookError(f"tiers must include {DEFAULT_TIER!r}")

        def known_currency(rule: Rule, where: str) -> Rule:
            if rule.currency != CNY and rule.currency not in fx:
                raise PriceBookError(f"{where}: no fx rate for {rule.currency}")
            return rule

        models: dict[str, ModelEntry] = {}
        for name, raw in _mapping(top.get("models", {}), "models").items():
            if is_experiment_model(name):
                # 内部实验模型永不对客户组织售卖（ADR-0018）
                raise PriceBookError(f"models.{name}: {EXPERIMENT_PREFIX}* models cannot be sold")
            entry = _mapping(raw, f"models.{name}")
            if set(entry) - {"base_cost", "ratio_ppm"}:
                raise PriceBookError(f"models.{name}: only base_cost and ratio_ppm are allowed")
            models[name] = ModelEntry(
                base_cost=known_currency(
                    parse_rule(entry.get("base_cost"), f"models.{name}.base_cost"),
                    f"models.{name}.base_cost",
                ),
                ratio_ppm=_int(entry.get("ratio_ppm"), f"models.{name}.ratio_ppm", positive=True),
            )

        channels: dict[str, ChannelEntry] = {}
        for name, raw in _mapping(top.get("channels", {}), "channels").items():
            entry = _mapping(raw, f"channels.{name}")
            if set(entry) - {"model", "cost"}:
                raise PriceBookError(f"channels.{name}: only model and cost are allowed")
            model = entry.get("model")
            if not isinstance(model, str) or not model:
                raise PriceBookError(f"channels.{name}.model must be a non-empty string")
            channels[name] = ChannelEntry(
                model=model,
                cost=known_currency(
                    parse_rule(entry.get("cost"), f"channels.{name}.cost"),
                    f"channels.{name}.cost",
                ),
            )

        exclusive: dict[str, dict[str, PriceRule]] = {}
        for org, raw in _mapping(top.get("exclusive", {}), "exclusive").items():
            rules: dict[str, PriceRule] = {}
            for model, spec in _mapping(raw, f"exclusive.{org}").items():
                where = f"exclusive.{org}.{model}"
                if model not in models:
                    # 专属价只覆盖已对外售卖的模型，不能借此开放未上架的模型
                    raise PriceBookError(f"{where}: model is not in models")
                parsed = parse_rule(spec, where)
                if parsed.currency != CNY:
                    raise PriceBookError(f"{where}: exclusive prices must be in CNY")
                rules[model] = parsed.rule
            exclusive[org] = rules
        try:
            points = PointPolicy.parse(top.get("points", {}))
            billing = BillingPolicy(**_mapping(top.get("billing", {}), "billing"))
        except (ValueError, TypeError) as exc:
            raise PriceBookError(str(exc)) from exc
        return cls(
            fx_rates=fx,
            tiers=tiers,
            models=models,
            channels=channels,
            exclusive=exclusive,
            points=points,
            billing=billing,
        )

    def _fx(self, currency: str) -> int:
        return PPM if currency == CNY else self.fx_rates[currency]

    def sell_rule(self, model: str, tier: str, org_id: str | None = None) -> PriceRule | None:
        """客户组织调用该模型的售价（人民币）；模型未上架或等级不存在时为 None。"""
        if model not in self.models or tier not in self.tiers:
            return None
        if org_id is not None and model in self.exclusive.get(org_id, {}):
            return self.exclusive[org_id][model]
        entry = self.models[model]
        return _scale(
            entry.base_cost.rule,
            self._fx(entry.base_cost.currency) * entry.ratio_ppm * self.tiers[tier],
            PPM**3,
        )

    def cost_rule(self, channel: str) -> PriceRule | None:
        """渠道成本价（人民币）；渠道未定价时为 None。"""
        entry = self.channels.get(channel)
        if entry is None:
            return None
        return _scale(entry.cost.rule, self._fx(entry.cost.currency), PPM)

    def sell_snapshot(self) -> dict[str, Any]:
        """网关热路径用的售价快照：已折算好的人民币规则，插件只需查表。"""
        return {
            "tiers": {
                tier: {
                    model: rule_to_spec(rule)
                    for model in self.models
                    if (rule := self.sell_rule(model, tier)) is not None
                }
                for tier in self.tiers
            },
            "exclusive": {
                org: {model: rule_to_spec(rule) for model, rule in rules.items()}
                for org, rules in self.exclusive.items()
                if rules
            },
        }
