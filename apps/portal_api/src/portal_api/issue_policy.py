"""部门令牌签发和来源修改的附加限制。RBAC 校验后执行，只能收紧。"""

import ipaddress
from datetime import datetime
from typing import Annotated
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
    dept = await session.get(
        Department, token.department_id, with_for_update={"read": True}, populate_existing=True
    )
    if dept is None or dept.status.value != "active":
        raise HTTPException(409, "部门不可用")
    policy = IssuePolicy.model_validate(dept.issue_policy)
    reasons = policy.denied(
        actor, token.models, token.allowed_cidrs, datetime.now(ZoneInfo("Asia/Shanghai")).hour
    )
    if reasons:
        raise HTTPException(403, "、".join(reasons))
