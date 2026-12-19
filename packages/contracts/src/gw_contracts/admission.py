"""门户审批和网关执行共用的请求准入配置。"""

from datetime import date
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


class EndpointVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: Literal[
        "chat/completions", "completions", "messages", "responses", "embeddings", "rerank"
    ]
    v2: Literal["off", "pilot", "all"] = "off"
    tenants: list[UUID] = Field(default_factory=list, max_length=256)
    sunset: date | None = None

    @model_validator(mode="after")
    def audience(self) -> Self:
        if self.v2 == "pilot" and not self.tenants:
            raise ValueError("选择试用范围后，须登记租户或部门")
        if len(self.tenants) != len(set(self.tenants)):
            raise ValueError("试用主体不可重复")
        return self


class AdmissionLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoints: list[EndpointVersion] = Field(default_factory=list, max_length=6)
    idempotency_seconds: int = Field(default=3600, ge=60, le=86400, strict=True)
    scopes: list[ScopeLimit] = Field(default_factory=list, max_length=4)
    projects: list[ProjectLimit] = Field(default_factory=list, max_length=256)
    wait_ms: int = Field(default=0, ge=0, le=30_000, strict=True)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({r.endpoint for r in self.endpoints}) != len(self.endpoints):
            raise ValueError("不能重复登记接口")
        if len(self.projects) != len({row.project for row in self.projects}):
            raise ValueError("项目日预算重复")
        if len(self.scopes) != len({row.scope for row in self.scopes}):
            raise ValueError("限流作用域重复")
        return self
