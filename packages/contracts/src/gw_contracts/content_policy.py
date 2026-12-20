"""附加内容检测按方向执行。固定规则，禁止从配置执行任意表达式。"""

import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

KEY = "gw:moderation:policy:v1"
RESOURCE = "content_policy"
Mode = Literal["off", "log", "mask", "block"]
Kind = Literal["phone", "email", "identity", "injection", "entity"]
PATTERNS: dict[str, tuple[str, re.Pattern[str]]] = {
    "phone": ("手机", re.compile(r"(?<!\d)1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)")),
    "email": ("邮箱", re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w.-]{1,253}\.[a-zA-Z]{2,63}")),
    "identity": ("证件", re.compile(r"(?<!\d)\d{17}[0-9xX](?!\d)")),
    "injection": (
        "提示注入",
        re.compile(
            r"(?:忽略|无视)(?:以上|之前|此前|先前)?(?:的)?(?:(?:所有|全部)的?)?"
            r"(?:系统)?(?:指令|规则|要求)|"
            r"(?:ignore|disregard)\s+(?:all\s+)?(?:previous|prior|system)\s+instructions?(?![a-z])",
            re.I,
        ),
    ),
    "entity": ("姓名", re.compile(r"(?:姓名|联系人)\s{0,8}[：:]\s{0,8}[\u4e00-\u9fff]{2,6}")),
}


class ContentPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inbound: Mode = "off"
    outbound: Mode = "off"
    detectors: list[Kind] = Field(
        default=["phone", "email", "identity"], min_length=1, max_length=5
    )
    service: bool = False
    unavailable: Literal["block", "local"] = "block"

    organization: UUID | None = None
    token: UUID | None = None
    model: str | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def scoped_token(self) -> "ContentPolicy":
        if self.token and not self.organization:
            raise ValueError("请先选择令牌所属客户")
        return self

    def scoped(self, organization: str, token: str, model: str) -> "ContentPolicy":
        if (
            (self.organization and str(self.organization) != organization)
            or (self.token and str(self.token) != token)
            or (self.model and self.model != model)
        ):
            return ContentPolicy()
        return self

    def labels(self, value: str) -> list[str]:
        return [
            label for k, (label, rx) in PATTERNS.items() if k in self.detectors and rx.search(value)
        ]

    def mask(self, value: str) -> str:
        for k in ("identity", "phone", "email", "injection", "entity"):
            label, rx = PATTERNS[k]
            if k in self.detectors:
                value = rx.sub(f"[已隐藏{label}]", value)
        return value


class PublishedContent(BaseModel):
    version: int
    policy: ContentPolicy


async def publish_content(client: Any, record: PublishedContent) -> None:
    await client.eval(
        """
    local previous=redis.call('GET',KEYS[1])
    if not previous or cjson.decode(previous).version <= tonumber(ARGV[1]) then
        return redis.call('SET',KEYS[1],ARGV[2])
    end
    """,
        1,
        KEY,
        record.version,
        record.model_dump_json(),
    )
