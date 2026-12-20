"""只读接收隔离恢复演练结果。不接受前端传入路径，也不执行恢复。"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class Drill(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    at: AwareDatetime
    engine: Literal["PostgreSQL 17"]
    seconds: int = Field(ge=0)
    backup_verified: bool
    before: int
    after: int
    entries: int
    difference: int
    target: Literal["ledger_checkpoint"]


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
        if data.at > now:
            raise ValueError
    except (ValueError, OSError):
        return Readiness(status="报告缺失或格式异常")
    q = (data.at.month - 1) // 3 + 1
    due = datetime(data.at.year + int(q == 4), 1 + 3 * (q % 4), 1, tzinfo=UTC)
    passed = data.backup_verified and (data.before, data.after, data.entries, data.difference) == (
        2,
        1,
        2,
        0,
    )
    return Readiness(
        status=("通过" if now < due else "本季度待演练") if passed else "未通过",
        evidence=data,
        due=due,
    )
