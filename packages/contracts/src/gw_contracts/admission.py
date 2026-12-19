"""门户审批和网关执行共用的请求准入配置。"""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ScopeLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["tenant", "key", "ip", "model"]
    rpm: int = Field(default=0, ge=0, le=10_000_000, strict=True)
    tpm: int = Field(default=0, ge=0, le=2_000_000_000, strict=True)
    parallel: int = Field(default=0, ge=0, le=100_000, strict=True)


class ProjectLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project: UUID
    daily_micros: int = Field(gt=0, le=10**15, strict=True)


class AdmissionLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: list[ScopeLimit] = Field(default_factory=list, max_length=4)
    projects: list[ProjectLimit] = Field(default_factory=list, max_length=256)
    wait_ms: int = Field(default=0, ge=0, le=30_000, strict=True)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len(self.projects) != len({row.project for row in self.projects}):
            raise ValueError("项目日预算重复")
        if len(self.scopes) != len({row.scope for row in self.scopes}):
            raise ValueError("限流作用域重复")
        return self
