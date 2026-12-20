"""最低成本路由的审批参数与短期诊断快照，不含令牌、正文、供应商地址和密钥。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

COST_PREFIX = "gw:route:cost:"
Profile = Literal["economy", "quality", "balanced"]
Tag = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")]
Percent = Annotated[int, Field(strict=True, ge=0, le=100)]


class CostInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    channel: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    quality: Percent
    retry_percent: Percent = 0


class CostRule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    priority: int = Field(strict=True, ge=1, le=100)
    model: str = Field(min_length=1, max_length=160)
    remaining_below: Percent = 0
    min_inputs: int = Field(default=0, ge=0, le=10**8, strict=True)
    action: Literal["prefer", "restrict"]
    targets: list[str] = Field(min_length=1, max_length=256)
    rollout: Percent = 0
    tags: list[Tag] = Field(default_factory=list, max_length=20)
    profile: Profile | None = None
    max_cost_micros: int = Field(default=0, ge=0, le=10**12, strict=True)


class CostPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    rules: list[CostRule] = Field(default_factory=list, max_length=64)
    profile: Profile = "economy"
    explore: int = Field(default=0, ge=0, le=10, strict=True)
    premium: Percent = 0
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
    excluded: Literal["quality", "unpriced", "failed", "rule", "cost_cap", ""]


class CostDecision(BaseModel):
    profile: Profile = "economy"
    exploring: bool = False
    max_cost_micros: int = 0
    model: str
    rule_priority: int | None = None
    rule_mode: Literal["shadow", "applied"] | None = None
    projected: str | None = None
    chosen: str | None
    input_tokens: int
    output_tokens: int
    floor: Percent
    candidates: list[CostCandidate]
