"""点点的影子换算。输入是同版本已确定的微元售价，禁止使用实际命中渠道改变客户报价。"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal, localcontext
from typing import Literal

from gw_domain.money import MICRO_PER_YUAN


@dataclass(frozen=True, slots=True)
class PointQuote:
    exact: str
    charged: str
    residue: str
    micros: int


@dataclass(frozen=True, slots=True)
class PointPolicy:
    points_per_yuan: int = 100
    contract_ppm: int = 1_000_000
    period_ppm: int = 1_000_000
    group_ppm: int = 1_000_000
    rounding: Literal["nearest", "up"] = "nearest"

    @classmethod
    def parse(cls, raw: object) -> "PointPolicy":
        if not isinstance(raw, dict) or set(raw) - {
            "points_per_yuan",
            "contract_ppm",
            "period_ppm",
            "group_ppm",
            "rounding",
        }:
            raise ValueError("invalid point policy")
        policy = cls(**raw)
        if policy.rounding not in ("nearest", "up"):
            raise ValueError("invalid point rounding")
        if type(policy.points_per_yuan) is not int or not 1 <= policy.points_per_yuan <= 1_000_000:
            raise ValueError("points_per_yuan must be between 1 and 1000000")
        factors = (policy.contract_ppm, policy.period_ppm, policy.group_ppm)
        if any(type(v) is not int or not 1 <= v <= 10_000_000 for v in factors):
            raise ValueError("invalid point multiplier")
        if not 10**17 <= policy.factor <= 10**19:
            raise ValueError("combined point multiplier must be between 0.1 and 10")
        return policy

    @property
    def factor(self) -> int:
        return self.contract_ppm * self.period_ppm * self.group_ppm

    def convert(self, sale_micros: int) -> PointQuote:
        if type(sale_micros) is not int or sale_micros < 0:
            raise ValueError("invalid sale amount")
        with localcontext() as ctx:
            ctx.prec = max(64, len(str(sale_micros)) + 35)
            exact = Decimal(sale_micros * self.points_per_yuan * self.factor) / (
                MICRO_PER_YUAN * 10**18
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
            )
