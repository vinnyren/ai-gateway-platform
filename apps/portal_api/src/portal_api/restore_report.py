"""只读接收隔离恢复演练结果。不接受前端传入路径，也不执行恢复。"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class GatewayHandover(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    at: AwareDatetime
    primary: int = Field(ge=100, le=599)
    secondary: int = Field(ge=100, le=599)
    repeated: int = Field(ge=100, le=599)


class Drill(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    at: AwareDatetime
    engine: Literal["PostgreSQL 16", "PostgreSQL 17"]
    seconds: int = Field(ge=0)
    backup_verified: bool
    before: int
    after: int
    entries: int
    difference: int
    target: Literal["ledger_checkpoint", "logical_snapshot", "physical_standby"]
    usage_rows: int | None = Field(default=None, ge=0)
    matched_rows: bool = False
    accounts_consistent: bool = False

    gateway: GatewayHandover | None = None
    replayed: bool = False
    promotion_ms: int | None = Field(default=None, gt=0)
    writable: bool = False

    def verified(self) -> bool:
        if not self.backup_verified or self.difference != 0:
            return False
        if self.target == "ledger_checkpoint":
            return self.engine == "PostgreSQL 17" and (self.before, self.after, self.entries) == (
                2,
                1,
                2,
            )
        if self.target == "physical_standby" and not (
            self.replayed and self.promotion_ms and self.writable
        ):
            return False
        return bool(
            self.before == self.after
            and self.before > 0
            and self.entries >= self.before * 2
            and self.usage_rows
            and self.matched_rows
            and self.accounts_consistent
        )


class Readiness(BaseModel):
    status: str
    evidence: Drill | None = None
    due: datetime | None = None


def read(path: str, now: datetime | None = None) -> Readiness:
    now = now or datetime.now(UTC)
    if not path:
        return Readiness(status="暂未接入")
    try:
        with Path(path).open("rb") as src:
            data = Drill.model_validate_json(src.read(8193))
        if data.at > now or (data.gateway and data.gateway.at > now):
            raise ValueError
    except (ValueError, OSError):
        return Readiness(status="报告缺失或格式异常")
    q = (data.at.month - 1) // 3 + 1
    due = datetime(data.at.year + int(q == 4), 1 + 3 * (q % 4), 1, tzinfo=UTC)
    passed = data.verified()
    return Readiness(
        status=("通过" if now < due else "本季度待演练") if passed else "未通过",
        evidence=data,
        due=due,
    )
