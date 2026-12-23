"""LiteLLM 客户层与门户之间的共享协议。网关读配置，不访问门户数据库。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

ACCESS_KEY = "gw:downstream:access:v1"
DELIVERIES = "gw:downstream:webhooks:v1"
READY_KEY = "gw:downstream:signer:v1"
IDENTIFIER_PATTERN = r"^[A-Za-z0-9_@+-][A-Za-z0-9._@:+-]{0,255}$"
CustomerIdentifier = Annotated[str, Field(pattern=IDENTIFIER_PATTERN)]


class CustomerAccess(BaseModel):
    token_id: UUID | None = None
    key_hash: str = Field(default="", repr=False)
    org_alias: CustomerIdentifier | None = None
    strict: bool = True
    webhook: bool = False
    revision: int = 0


class CustomerDelivery(BaseModel):
    at: datetime
    event: Literal["budget_crossed", "soft_budget_crossed"]
    scope: Literal["customer_org", "customer_team", "customer_member", "customer_tag"]
    entity_id: str
    status: Literal["delivered", "failed", "unconfigured"]
    http_status: int | None = None
    attempts: int
