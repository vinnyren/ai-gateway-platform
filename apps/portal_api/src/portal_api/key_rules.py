"""签发与变更共用已复核的门户规则。引擎 key_alias 始终是不可变的令牌 UUID。"""

import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.models import AuditLog

REVISION = "routing.revision"


class KeyRules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    style: Literal["free", "slug", "ascii"] = "free"
    prefix: str = Field(default="", pattern=r"^[A-Za-z0-9._-]{0,24}$")
    rpm: int = Field(default=0, ge=0, le=10000000)
    tpm: int = Field(default=0, ge=0, le=2000000000)
    parallel: int = Field(default=0, ge=0, le=100000)
    pseudonym: bool = False

    @model_validator(mode="after")
    def compatible(self) -> "KeyRules":
        if self.prefix and not self.valid(self.prefix + "abc"):
            raise ValueError("固定前缀不符合所选的命名规则")
        return self

    def valid(self, name: str) -> bool:
        if not name.startswith(self.prefix):
            return False
        if self.style == "free":
            return True
        pattern = (
            r"[a-z][a-z0-9-]{2,63}" if self.style == "slug" else r"[A-Za-z][A-Za-z0-9._-]{2,63}"
        )
        return bool(re.fullmatch(pattern, name))

    def limits(self) -> dict[str, int]:
        return {
            k: v
            for k, v in (
                ("rpm_limit", self.rpm),
                ("tpm_limit", self.tpm),
                ("max_parallel_requests", self.parallel),
            )
            if v
        }

    def verify_changes(self, changes: dict[str, object]) -> None:
        for k, maximum in self.limits().items():
            if k in changes and (
                not isinstance(value := changes[k], int) or not 0 < value <= maximum
            ):
                raise HTTPException(422, f"{k} 必须为正数且不得超过已审批上限 {maximum}")


async def approved_rules(session: AsyncSession) -> KeyRules:
    row = await session.scalar(
        select(AuditLog.after)
        .where(AuditLog.action == REVISION)
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    return KeyRules.model_validate((row or {}).get("key_rules", {}))
