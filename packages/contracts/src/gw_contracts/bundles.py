"""网关采集的阶段证据。对外按次，对内按实际产出阶段及各自渠道成本计价。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from gw_domain.price_book import PriceBook
from gw_domain.pricing import Usage, compute_amount

BUNDLE_KEY = "gw:bundle:products"


class BundleConfig(BaseModel, extra="forbid"):
    version: str
    members: list[str] = Field(min_length=2, max_length=32)
    channels: dict[str, list[str]]
    revisions: dict[str, str] = Field(default_factory=dict)
    combination: Literal["router", "pipeline", "ensemble"]
    threshold_bps: int = Field(default=-1500, ge=-10000, le=0)
    rollout: int = Field(ge=1, le=100)
    audience: str


class Stage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    model: str
    channel: str
    usage: Usage
    produced: bool
    cost_micros: int | None = None


def prorated_sale(fixed: int, completed: int, count: int, succeeded: bool) -> int:
    """未执行和失败的成员不计价，按实际产出比例折算，最后一次舍入到微元。"""
    if not succeeded:
        return 0
    if not 0 <= completed <= count or count == 0:
        raise ValueError("组合阶段数量有误")
    return (fixed * completed + count // 2) // count


class BundleEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: str
    threshold_bps: int = Field(ge=-10000, le=0)
    combination: Literal["router", "pipeline", "ensemble"]
    stages: tuple[Stage, ...] = Field(min_length=2, max_length=32)

    def sale(self, fixed: int, succeeded: bool) -> int:
        return prorated_sale(
            fixed, sum(stage.produced for stage in self.stages), len(self.stages), succeeded
        )

    def costs(self, book: PriceBook) -> tuple[list[Stage], int | None]:
        rows = []
        total = 0
        missing = False
        for stage in self.stages:
            price = book.cost_rule(stage.channel)
            channel = book.channels.get(stage.channel)
            cost: int | None = 0
            if stage.produced:
                if price is None or not channel or channel.model != stage.model:
                    cost = None
                    missing = True
                else:
                    cost = compute_amount(price, stage.usage)
                    total += cost
            rows.append(stage.model_copy(update={"cost_micros": cost}))
        return rows, None if missing else total


def review(
    revenue: int | None, cost: int | None, threshold_bps: int, fixed: int, sale: int
) -> tuple[str | None, int | None]:
    """调价提案按实际完成比例还原到完整按次保本价，不修改当前价目。"""
    if cost is None:
        return "缺少成员成本，请补录渠道价格", None
    if revenue is not None and (revenue - cost) * 10000 < threshold_bps * revenue:
        if sale <= 0 or not revenue:
            return "无收入产生成本，请核查降级或失败记录", None
        return "组合毛利低于阈值，请复核按次价", (cost * fixed + revenue - 1) // revenue
    return None, None
