"""组合计费核查与基于假设成本的试算。试算不走真实调用或记账。"""

from datetime import datetime

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.bundles import BundleEvidence, Stage, review
from gw_domain.pricing import Usage


class EstimateMember(BaseModel, extra="forbid"):
    produced: bool
    cost_micros: int = Field(ge=0, le=1000000000000)


class Estimate(BaseModel, extra="forbid"):
    members: list[EstimateMember] = Field(min_length=2, max_length=32)
    final_micros: int = Field(ge=0, le=1000000000000)
    fixed_micros: int = Field(ge=1, le=1000000000000)
    threshold_bps: int = Field(ge=-10000, le=0)


class EstimateResult(BaseModel):
    sale_micros: int
    cost_micros: int
    margin_micros: int
    warning: str | None
    proposed_micros: int | None


def quote(body: Estimate) -> EstimateResult:
    stages = tuple(
        Stage(model=str(i), channel="", usage=Usage(), produced=x.produced)
        for i, x in enumerate(body.members)
    )
    evidence = BundleEvidence(
        version="preview", threshold_bps=body.threshold_bps, combination="pipeline", stages=stages
    )
    success = any(m.produced for m in body.members)
    sale = evidence.sale(body.fixed_micros, success)
    cost = sum(x.cost_micros for x in body.members if x.produced) + (
        body.final_micros if success else 0
    )
    warning, proposed = review(sale, cost, body.threshold_bps, body.fixed_micros, sale)
    return EstimateResult(
        sale_micros=sale,
        cost_micros=cost,
        margin_micros=sale - cost,
        warning=warning,
        proposed_micros=proposed,
    )


class BundleRecord(BaseModel):
    at: datetime
    model: str
    version: str
    mode: str
    price_version: int
    fixed_micros: int
    sale_micros: int
    revenue_micros: int | None
    cost_micros: int | None
    margin_micros: int | None
    threshold_bps: int
    stages: list[Stage]
    warning: str | None
    proposed_micros: int | None


class Transition(BaseModel):
    model: str
    successor: str
    replacement: str
    count: int
    remaining_micros: int
    due_micros: int


class BundleReport(BaseModel):
    records: list[BundleRecord]
    transitions: list[Transition]
    losses: list[str]


async def report(session: AsyncSession) -> BundleReport:
    rows = (
        await session.execute(
            text("SELECT * FROM bundle_settlement ORDER BY at DESC,settle_key DESC LIMIT 100")
        )
    ).mappings()
    summary = (
        await session.execute(
            text("""
        SELECT model,successor,replacement,count(*) count,sum(remaining_micros) remaining_micros,
               sum(greatest(0,price_micros-remaining_micros)) due_micros
        FROM catalog_transition GROUP BY model,successor,replacement ORDER BY max(at) DESC LIMIT 100
    """)
        )
    ).mappings()
    losses = await session.scalars(
        text("""
        WITH months AS (
          SELECT model, date_trunc('month', at AT TIME ZONE 'Asia/Shanghai') AS month,
              sum(margin_micros) net
          FROM bundle_settlement WHERE margin_micros IS NOT NULL
          AND at >= (date_trunc('month',now() AT TIME ZONE 'Asia/Shanghai')-interval '2 months')
              AT TIME ZONE 'Asia/Shanghai'
          AND at < date_trunc('month',now() AT TIME ZONE 'Asia/Shanghai')
              AT TIME ZONE 'Asia/Shanghai'
          GROUP BY model,month
        )
        SELECT model FROM months WHERE net<0 GROUP BY model HAVING count(*)=2 ORDER BY model
    """)
    )
    return BundleReport(
        records=[BundleRecord.model_validate(r) for r in rows],
        transitions=[Transition.model_validate(r) for r in summary],
        losses=list(losses),
    )
