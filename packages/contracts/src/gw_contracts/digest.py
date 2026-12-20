"""仅组织标识和周期金额进入已登记的平台签名通道。"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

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


class DigestResult(BaseModel):
    status: Literal["delivered", "failed", "unconfigured", "expired"] = "unconfigured"
    http_status: int | None = None
    attempts: int = 0
