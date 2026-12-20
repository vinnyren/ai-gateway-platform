"""按请求开始时的价目版本计算点点。现金售价和渠道成本保持独立。"""

from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal, localcontext
from typing import Literal

from gw_domain.money import MICRO_PER_YUAN
from gw_domain.plans import BILLING_TZ

PPM = 1_000_000
_STAGES = ("channel", "period", "group", "volume", "plan")


@dataclass(frozen=True, slots=True)
class PointQuote:
    exact: str
    charged: str
    residue: str
    micros: int
    sale_micros: int
    points_per_yuan: int
    factors_ppm: tuple[int, ...]
    matched_rules: tuple[int, ...]
    bounded: bool


@dataclass(frozen=True, slots=True)
class PointRule:
    """等级等同于合同客户组。时段按北京小时，区间左闭右开，可跨夜。"""

    stage: Literal["channel", "period", "group", "volume", "plan"]
    ppm: int
    model: str = "*"
    channel: str = "*"
    group: str = "*"
    start: int = 0
    end: int = 24
    minimum: int = 0
    maximum: int | None = None
    priority: int = 0
    stop: bool = False

    def __post_init__(self) -> None:
        valid = (
            self.stage in _STAGES
            and all(
                type(x) is int
                for x in (self.ppm, self.start, self.end, self.minimum, self.priority)
            )
            and 0 < self.ppm <= 10 * PPM
            and 0 <= self.start < 24
            and 0 <= self.end <= 24
            and self.start != self.end
            and self.minimum >= 0
            and (
                self.maximum is None or (type(self.maximum) is int and self.maximum > self.minimum)
            )
            and type(self.stop) is bool
            and all(
                isinstance(s, str) and 0 < len(s.strip()) <= 255
                for s in (self.model, self.group, self.channel)
            )
            and "*" not in self.model[:-1]
        )
        if not valid:
            raise ValueError("invalid point rule")

    def matches(self, model: str, channel: str, group: str, hour: int, tokens: int) -> bool:
        return (
            (model.startswith(self.model[:-1]) if self.model.endswith("*") else model == self.model)
            and self.channel in ("*", channel)
            and self.group in ("*", group)
            and (
                self.start <= hour < self.end
                if self.start < self.end
                else hour >= self.start or hour < self.end
            )
            and self.minimum <= tokens
            and (self.maximum is None or tokens < self.maximum)
        )

    @property
    def rank(self) -> tuple[int, int]:
        return (len(self.model) if self.model.endswith("*") else 256, self.priority)


@dataclass(frozen=True, slots=True)
class PointPolicy:
    points_per_yuan: int = 100
    contract_ppm: int = PPM
    period_ppm: int = PPM
    group_ppm: int = PPM
    rounding: Literal["nearest", "up"] = "nearest"
    rules: tuple[PointRule, ...] = ()

    @classmethod
    def parse(cls, raw: object) -> "PointPolicy":
        if not isinstance(raw, dict) or set(raw) - set(asdict(cls())):
            raise ValueError("invalid point policy")
        rules = raw.get("rules", [])
        if not isinstance(rules, list) or len(rules) > 100:
            raise ValueError("expected up to 100 point rules")
        try:
            policy = cls(**{**raw, "rules": tuple(PointRule(**item) for item in rules)})
        except TypeError as e:
            raise ValueError("invalid point rule fields") from e
        if policy.rounding not in ("nearest", "up"):
            raise ValueError("invalid point rounding")
        if type(policy.points_per_yuan) is not int or not 1 <= policy.points_per_yuan <= PPM:
            raise ValueError("points_per_yuan must be between 1 and 1000000")
        factors = (policy.contract_ppm, policy.period_ppm, policy.group_ppm)
        if any(type(v) is not int or not 1 <= v <= 10 * PPM for v in factors):
            raise ValueError("invalid point multiplier")
        if not 10**17 <= policy.contract_ppm * policy.period_ppm * policy.group_ppm <= 10**19:
            raise ValueError("combined point multiplier must be between 0.1 and 10")
        return policy

    def convert(
        self,
        sale_micros: int,
        *,
        model: str = "",
        channel: str = "",
        group: str = "",
        at: datetime | None = None,
        tokens: int = 0,
    ) -> PointQuote:
        if type(sale_micros) is not int or sale_micros < 0:
            raise ValueError("invalid sale amount")
        if self.rules and (at is None or at.tzinfo is None):
            raise ValueError("point rules need a timezone-aware request time")
        hour = at.astimezone(BILLING_TZ).hour if at else 0
        factors: list[int] = []
        hits: list[int] = []
        defaults = (self.contract_ppm, self.period_ppm, self.group_ppm, PPM, PPM)
        numerator = denominator = 1
        for stage, default in zip(_STAGES, defaults, strict=True):
            # 在同阶段只命中一条，完全平局取配置在前的规则。
            winner = max(
                (
                    (r.rank, -i, r)
                    for i, r in enumerate(self.rules, 1)
                    if r.stage == stage and r.matches(model, channel, group, hour, tokens)
                ),
                default=None,
            )
            factor = winner[2].ppm if winner else default
            factors.append(factor)
            numerator *= factor
            denominator *= PPM
            if winner:
                hits.append(-winner[1])
                if winner[2].stop:
                    break
        safe = min(10 * denominator, max(denominator // 10, numerator))
        with localcontext() as ctx:
            ctx.prec = max(80, len(str(sale_micros)) + 55)
            exact = Decimal(sale_micros * self.points_per_yuan * safe) / (
                MICRO_PER_YUAN * denominator
            )
            charged = exact.quantize(
                Decimal("0.01"), ROUND_UP if self.rounding == "up" else ROUND_HALF_UP
            )
            micros = (charged * MICRO_PER_YUAN / self.points_per_yuan).to_integral_value(
                ROUND_HALF_UP
            )
            return PointQuote(
                format(exact, "f"),
                format(charged, "f"),
                format((exact - charged).normalize(), "f"),
                int(micros),
                sale_micros,
                self.points_per_yuan,
                tuple(factors),
                tuple(hits),
                safe != numerator,
            )

    def reserve_units(self, sale_micros: int, model: str, group: str, at: datetime) -> int:
        """未知渠道和实际用量时，按匹配时段、客户组与模型求安全上界（百分之一点）。"""
        hour = at.astimezone(BILLING_TZ).hour
        defaults = (self.contract_ppm, self.period_ppm, self.group_ppm, PPM, PPM)
        candidates: list[int] = []
        factor = 1
        for i, (stage, default) in enumerate(zip(_STAGES, defaults, strict=True)):
            applicable = [
                r
                for r in self.rules
                if r.stage == stage and r.matches(model, r.channel, group, hour, r.minimum)
            ]
            if any(r.stop for r in applicable):
                candidates.append(
                    factor * max(r.ppm for r in applicable if r.stop) * PPM ** (4 - i)
                )
            factor *= max([default, *(r.ppm for r in applicable)])
        scale = PPM**5
        upper = min(10 * scale, max(scale // 10, factor, *candidates))
        denominator = MICRO_PER_YUAN * scale
        bias = denominator - 1 if self.rounding == "up" else denominator // 2
        return (sale_micros * self.points_per_yuan * 100 * upper + bias) // denominator
