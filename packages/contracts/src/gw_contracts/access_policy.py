"""令牌访问范围。审核时间按北京时间，跨午夜的区间允许次日结束。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from gw_domain.network import normalize_cidrs

Hour = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
Region = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_-]{1,23}$")]
Endpoint = Literal[
    "chat",
    "messages",
    "responses",
    "embedding",
    "rerank",
    "text",
    "image_generation",
    "audio_transcription",
    "passthrough",
    "google_text",
]


class AccessPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    denied_cidrs: list[str] = Field(default_factory=list, max_length=16)
    regions: list[Region] = Field(default_factory=list, max_length=32)
    endpoints: list[Endpoint] = Field(default_factory=list, max_length=10)
    start: Hour | None = None
    end: Hour | None = None

    @field_validator("denied_cidrs")
    @classmethod
    def networks(cls, values: list[str]) -> list[str]:
        return normalize_cidrs(values)

    @model_validator(mode="after")
    def check_period(self) -> Self:
        if (self.start is None) != (self.end is None) or (self.start and self.start == self.end):
            raise ValueError("须同时指定不同的开始、结束时间")
        return self
