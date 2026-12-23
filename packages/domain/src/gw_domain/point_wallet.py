"""点点以整数百分之一点记账。交易中只在折算金额时舍入。"""

from dataclasses import dataclass
from datetime import datetime, timedelta


class WalletError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Batch:
    id: str
    source: str
    unit: str
    quantity: int
    remaining: int
    price_micros: int
    starts: datetime
    expires: datetime | None
    models: list[str]
    rate: int
    rate_id: int

    def active(self, at: datetime) -> bool:
        return self.starts <= at and (self.expires is None or at < self.expires)

    def refund(self, units: int) -> int:
        if self.source != "paid" or not 0 < units <= self.remaining:
            raise WalletError("仅可退还本组织付费批次的剩余点数")
        # 对余额价值做差，拆成多笔退款也不能多退一个微元。
        amount = value(self.remaining, self.rate) - value(self.remaining - units, self.rate)
        if not amount:
            raise WalletError("本次退款不足 1 微元")
        return amount

    def upgrade_credit(self, at: datetime) -> int:
        if self.source != "plan" or not self.active(at) or self.expires is None:
            raise WalletError("只能升级有效期内的套餐")
        remaining = (self.expires - at) // _TICK
        total = (self.expires - self.starts) // _TICK
        return min(self.price_micros * remaining // total, self.unused_credit)

    @property
    def unused_credit(self) -> int:
        return self.price_micros * self.remaining // self.quantity


_TICK = timedelta(microseconds=1)


def value(units: int, rate: int) -> int:
    """按原始汇率将百分之一点折合为微元，四舍五入。"""
    return (units * 10000 + rate // 2) // rate


@dataclass(frozen=True, slots=True)
class Entry:
    batch: str
    units: int
    covered: int = 0


def allocate(
    batches: list[Batch],
    at: datetime,
    model: str,
    tokens: int,
    charged: int,
    *,
    reserved: dict[str, int] | None = None,
    addon_first: bool = False,
) -> list[Entry]:
    """调用按请求数或 token 整笔覆盖。点数额度允许跨多个批次拆分。"""
    order = ("addon", "plan", "gift", "paid") if addon_first else ("plan", "addon", "gift", "paid")
    selected: list[Entry] = []
    left = charged
    for lot in sorted(
        batches,
        key=lambda b: (
            order.index(b.source),
            b.expires or b.starts,
            b.starts,
            b.id,
        ),
    ):
        if left == 0:
            break
        if (
            not lot.active(at)
            or lot.remaining <= 0
            or not ("*" in lot.models or model in lot.models)
        ):
            continue
        available = (
            lot.remaining if reserved is None else min(reserved.get(lot.id, 0), lot.remaining)
        )
        if available <= 0:
            continue
        if lot.unit != "points":
            need = 1 if lot.unit == "requests" else tokens
            if left != charged or not 0 < need <= available:
                continue
            return [Entry(lot.id, -need, left)]
        take = min(available, left)
        left -= take
        selected.append(Entry(lot.id, -take, take))
    if left:
        raise WalletError("点点额度不足，未扣减任何批次")
    return selected
