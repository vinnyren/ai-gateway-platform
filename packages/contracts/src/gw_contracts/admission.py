"""门户审批和网关执行共用的请求准入配置。"""

from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from gw_contracts.governance import Ceiling, RegionNetwork, check_networks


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
        "chat/completions",
        "completions",
        "messages",
        "responses",
        "embeddings",
        "rerank",
        "images/generations",
        "audio/transcriptions",
    ]
    v2: Literal["off", "pilot", "all"] = "off"
    tenants: list[UUID] = Field(default_factory=list, max_length=256)
    sunset: date | None = None
    retire: bool = False

    @model_validator(mode="after")
    def audience(self) -> Self:
        if self.retire and (not self.sunset or self.v2 != "all"):
            raise ValueError("定时停用 v1 须指定日期并向全部租户开放 v2")
        if self.v2 == "pilot" and not self.tenants:
            raise ValueError("选择试用范围后，须登记租户或部门")
        if len(self.tenants) != len(set(self.tenants)):
            raise ValueError("试用主体不可重复")
        return self


class AdmissionLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    semantic_customers: list[UUID] = Field(default_factory=list, max_length=256)
    chat_aliases: dict[str, str] = Field(
        default_factory=dict, max_length=64, exclude_if=lambda v: not v
    )
    networks: list[RegionNetwork] = Field(default_factory=list, max_length=512)
    ceilings: list[Ceiling] = Field(default_factory=list, max_length=1024)
    require_project: bool = Field(default=False, strict=True)
    endpoints: list[EndpointVersion] = Field(default_factory=list, max_length=6)
    idempotency_seconds: int = Field(default=3600, ge=60, le=86400, strict=True)
    scopes: list[ScopeLimit] = Field(default_factory=list, max_length=4)
    projects: list[ProjectLimit] = Field(default_factory=list, max_length=256)
    max_attempts: int = Field(default=8, ge=1, le=32, strict=True)
    first_token_ms: int = Field(default=0, ge=0, le=600000, strict=True)
    connect_ms: int = Field(default=0, ge=0, le=600000, strict=True)
    breaker_samples: int = Field(default=20, ge=2, le=100, strict=True)
    breaker_percent: int = Field(default=0, ge=0, le=100, strict=True)
    fallback_text: str = Field(default="", max_length=300)
    default_output: int = Field(default=0, ge=0, le=1000000, strict=True)
    wait_ms: int = Field(default=0, ge=0, le=30_000, strict=True)

    def runtime(self) -> dict[str, object]:
        # 保持没有新增授权的既有修订与网关指纹兼容。
        return self.model_dump(
            mode="json", exclude=set() if self.semantic_customers else {"semantic_customers"}
        )

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len(self.semantic_customers) != len(set(self.semantic_customers)):
            raise ValueError("语义缓存主体不能重复")
        check_networks(self.networks)
        if len({(c.level, c.subject, c.period) for c in self.ceilings}) != len(self.ceilings):
            raise ValueError("同一层级、主体和周期只能设置一个额度")
        if any(
            c.level == "project"
            and c.period == "day"
            and any(p.project == c.subject for p in self.projects)
            for c in self.ceilings
        ):
            raise ValueError("请保留一条项目日预算")
        if len({r.endpoint for r in self.endpoints}) != len(self.endpoints):
            raise ValueError("不能重复登记接口")
        if len(self.projects) != len({row.project for row in self.projects}):
            raise ValueError("项目日预算重复")
        if len(self.scopes) != len({row.scope for row in self.scopes}):
            raise ValueError("限流作用域重复")
        return self
