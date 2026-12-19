"""最低成本路由的审批参数与短期诊断快照，不含令牌、正文、供应商地址和密钥。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

COST_PREFIX = "gw:route:cost:"
Percent = Annotated[int, Field(strict=True, ge=0, le=100)]


class CostInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    channel: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    quality: Percent
    retry_percent: Percent = 0


class CostPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    floor: Percent = 0
    live_retry: bool = Field(default=False, strict=True)
    channels: list[CostInput] = Field(default_factory=list, max_length=256)


class CostCandidate(BaseModel):
    channel: str
    quality: Percent | None
    retry_percent: Percent
    live_samples: int = Field(default=0, ge=0)
    input_rate: float | None
    output_rate: float | None
    score_micros: float | None
    excluded: Literal["quality", "unpriced", "failed", ""]


class CostDecision(BaseModel):
    model: str
    chosen: str | None
    input_tokens: int
    output_tokens: int
    floor: Percent
    candidates: list[CostCandidate]
