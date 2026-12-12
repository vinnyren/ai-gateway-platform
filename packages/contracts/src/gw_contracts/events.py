"""LiteLLM 插件发往 portal_worker 的事件。

事件是结算的唯一事实来源；字段只增不改，新增字段必须有默认值。
"""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class PrincipalKind(StrEnum):
    """令牌归属的主体类型。"""

    CUSTOMER_ORG = "customer_org"
    DEPARTMENT = "department"


class UsageTokens(BaseModel):
    """归一化后的用量，各字段互不重叠（见 gw_domain.pricing.Usage）。"""

    model_config = ConfigDict(frozen=True)

    input_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)


class UsageEvent(BaseModel):
    """一次调用结束（成功、失败或被内容安全截断）后产生的结算事件。"""

    model_config = ConfigDict(frozen=True)

    schema_version: int = 1
    call_id: str = Field(min_length=1, description="litellm_call_id，结算幂等键")
    principal_kind: PrincipalKind
    principal_id: str
    token_id: str
    project_id: str | None = None
    model: str
    channel_id: str
    usage: UsageTokens
    response_cost: float | None = Field(
        default=None, description="LiteLLM 计算的成本，仅用于对账（ADR-0008）"
    )
    price_version: int | None = Field(default=None, description="预扣时使用的价目表版本")
    succeeded: bool
    occurred_at: datetime
