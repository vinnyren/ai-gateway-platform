"""内控各层预算、网关地域对照与归属规则。"""

from datetime import datetime
from ipaddress import ip_network
from itertools import pairwise
from typing import Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from gw_contracts.access_policy import Region
from gw_domain.network import allowed, normalize_cidrs, parse_ip

Period = Literal["day", "week", "month", "year"]


TEAM_SIGNALS = "gw:team:signals"
CIRCUIT_HOLDS = "gw:route:held"


class Ceiling(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["organization", "team", "project", "key"]
    subject: UUID | None = None
    period: Period
    micros: int = Field(gt=0, le=10**15, strict=True)

    thresholds: list[int] = Field(default=[70, 85, 95], max_length=5)

    @field_validator("thresholds")
    @classmethod
    def ordered_percent(cls, values: list[int]) -> list[int]:
        if sorted(set(values)) != values or any(not 1 <= v <= 100 for v in values):
            raise ValueError("阈值须为从小到大、不重复的百分比")
        return values

    @model_validator(mode="after")
    def scope(self) -> Self:
        if (self.level == "organization") != (self.subject is None):
            raise ValueError("组织覆盖全部内控部门，其他层级须指定主体")
        return self

    def key(self, now: datetime) -> str:
        if self.level == "project" and self.period == "day":
            return f"gw:project:daily:{self.subject}:{(int(now.timestamp()) + 28800) // 86400}"
        fmt = {"day": "%Y%m%d", "month": "%Y%m", "week": "%G%V", "year": "%Y"}[self.period]
        period = now.astimezone(ZoneInfo("Asia/Shanghai")).strftime(fmt)
        return f"gw:hierarchy:{self.level}:{self.subject or 'internal'}:{self.period}:{period}"

    @property
    def ttl(self) -> int:
        return 86400 * {"day": 3, "week": 9, "month": 33, "year": 368}[self.period]


class RegionNetwork(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Region
    cidr: str

    @field_validator("cidr")
    @classmethod
    def network(cls, v: str) -> str:
        return normalize_cidrs([v])[0]


def check_networks(rows: list[RegionNetwork]) -> None:
    # 同一地址必须唯一归属，防止重叠网段绕开拒绝规则。
    items = sorted(
        (n.version, int(n.network_address), int(n.broadcast_address))
        for n in (ip_network(r.cidr) for r in rows)
    )
    for a, b in pairwise(items):
        if a[0] == b[0] and a[2] >= b[1]:
            raise ValueError("地域映射网段存在重复或交叉")


def lookup(rows: list[RegionNetwork], address: str) -> str | None:
    ip = parse_ip(address)
    if ip is None:
        raise ValueError("请使用有效的 IPv4 或 IPv6 地址")
    return next((r.code for r in rows if allowed(ip, [r.cidr])), None)
