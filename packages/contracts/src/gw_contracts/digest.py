"""账单摘要和最小风险事件进入平台签名通道。"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

RISK_PENDING = "gw:risk:pending:v1"
PENDING = "gw:digest:pending:v1"
RECEIPT = "gw:digest:receipt:v1:"


class DigestEvent(BaseModel, extra="forbid"):
    id: uuid.UUID
    event: Literal["billing_digest", "budget_threshold"]
    org: uuid.UUID
    period: str
    spend_micros: int
    budget_micros: int | None
    threshold: int | None
    expires: datetime


class RiskEvent(BaseModel, extra="forbid"):
    """不发送令牌别名、调用明细、联系方式或组织名称。"""

    id: uuid.UUID
    event: Literal["usage_risk"] = "usage_risk"
    org: uuid.UUID
    level: str = Field(pattern="^P[123]$")
    recovered: bool
    observed_at: datetime
    expires: datetime


class DigestResult(BaseModel):
    status: Literal["delivered", "failed", "unconfigured", "expired"] = "unconfigured"
    http_status: int | None = None
    attempts: int = 0
