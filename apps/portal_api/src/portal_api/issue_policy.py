"""部门令牌签发和来源修改的附加限制。RBAC 校验后执行，只能收紧。"""

import ipaddress
from datetime import datetime
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.network import allowed, parse_ip
from portal_api import audit
from portal_api.api.schemas import AllowedCidrs
from portal_api.models import ApiToken, Department

Text = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S+$")]


class IssuePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hours_from: int = Field(default=0, ge=0, le=23)
    hours_until: int = Field(default=24, ge=1, le=24)
    models: list[Text] = Field(default_factory=list, max_length=50)
    groups: list[Text] = Field(default_factory=list, max_length=30)
    operators: AllowedCidrs = Field(default_factory=list)
    sources: AllowedCidrs = Field(default_factory=list)
    mfa: bool = False

    @model_validator(mode="after")
    def check_hours(self) -> "IssuePolicy":
        if self.hours_until <= self.hours_from:
            raise ValueError("结束小时必须晚于起始小时")
        return self

    def denied(
        self, actor: audit.Actor, models: list[str], sources: list[str], hour: int
    ) -> list[str]:
        reasons = []
        if not self.hours_from <= hour < self.hours_until:
            reasons.append("不在允许操作时段")
        if self.groups and not set(self.groups).intersection(actor.groups):
            reasons.append("身份标签不匹配")
        if self.mfa and not actor.mfa:
            reasons.append("需要多因素认证")
        ip = parse_ip(actor.peer)
        if self.operators and (ip is None or not allowed(ip, self.operators)):
            reasons.append("操作地址不在允许范围内")
        if self.models and (not models or set(models) - set(self.models)):
            reasons.append("须显式指定允许的模型")
        if self.sources:
            nets = [ipaddress.ip_network(c) for c in self.sources]
            if not sources or any(
                not any(
                    n.version == a.version and a.prefixlen <= n.prefixlen and n.network_address in a
                    for a in nets
                )
                for n in map(ipaddress.ip_network, sources)
            ):
                reasons.append("令牌来源须限制在允许的网段内")
        return reasons


async def check_issue_policy(session: AsyncSession, token: ApiToken, actor: audit.Actor) -> None:
    if not token.department_id:
        return
    reasons = await evaluate_chain(
        session, token.department_id, actor, token.models, token.allowed_cidrs
    )
    if reasons:
        raise HTTPException(403, "、".join(reasons))


async def evaluate_chain(
    session: AsyncSession,
    department_id: UUID,
    actor: audit.Actor,
    models: list[str],
    sources: list[str],
    draft: IssuePolicy | None = None,
) -> list[str]:
    """签发、缩放来源和仿真共用。下级只能叠加，不能覆盖上级的限制。"""
    hour = datetime.now(ZoneInfo("Asia/Shanghai")).hour
    current: UUID | None = department_id
    seen: set[UUID] = set()
    reasons = []
    while current is not None:
        if current in seen or len(seen) >= 64:
            raise HTTPException(409, "请先修复部门层级")
        seen.add(current)
        dept = await session.get(
            Department, current, with_for_update={"read": True}, populate_existing=True
        )
        if dept is None or dept.status.value != "active":
            raise HTTPException(409, "部门或上级部门不可用")
        policy = (
            draft
            if draft is not None and current == department_id
            else IssuePolicy.model_validate(dept.issue_policy)
        )
        for problem in policy.denied(actor, models, sources, hour):
            reasons.append(
                problem if current == department_id else f"上级部门第{len(seen) - 1}层 · {problem}"
            )
        current = dept.parent_id
    return reasons
