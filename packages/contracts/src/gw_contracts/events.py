"""LiteLLM 插件发往 portal_worker 的事件。

事件是结算的唯一事实来源；字段只增不改，新增字段必须有默认值。
"""

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from gw_contracts.bundles import BundleEvidence


class PrincipalKind(StrEnum):
    """令牌归属的主体类型。"""

    CUSTOMER_ORG = "customer_org"
    DEPARTMENT = "department"


CUSTOMER_ORG_FIELD = "gw_customer_org_id"
"""门户签发的客户 key / team metadata 里记客户组织 id 的字段名。

不能叫 customer_org_id：LiteLLM 1.113 起把 key metadata 中的 customer_org_id / customer_team_id /
customer_member_id 当作它自带的「客户用量」层级绑定，要求在它自己的客户组织表里存在，否则 403。
"""

ALLOWED_CIDRS_FIELD = "allowed_cidrs"
"""门户签发的 key metadata 里记来源 IP 白名单的字段名（规范化网段列表，空或缺失表示不限）。"""

USAGE_STREAM = "usage_events"
"""结算事件所在的 Valkey Stream（ADR-0012）。"""


def hold_settle_key(hold_id: str) -> str:
    """客户调用的账本、结算记录及留存核验共用网关预扣号。"""
    return f"usage:{hold_id}"


class UsageSource(StrEnum):
    UPSTREAM = "upstream"  # 上游返回的 usage
    ESTIMATED = "estimated"  # 插件按已下发内容估算（如内容安全截断，PoC #9）


class UsageTokens(BaseModel):
    """归一化后的用量，各字段互不重叠（见 gw_domain.pricing.Usage）。"""

    model_config = ConfigDict(frozen=True)

    input_tokens: int = Field(default=0, ge=0)
    cache_read_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)


def _positive_int(value: object) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def normalize_usage(usage: dict[str, Any]) -> UsageTokens:
    """把 OpenAI 形状的 usage（LiteLLM usage_object）归一化为互不重叠的字段。

    prompt_tokens 含缓存读写，completion_tokens 含推理 token（见 gw_domain.pricing.Usage）。
    """
    # Anthropic Messages 原生回报的 input_tokens 不包含缓存读写，不能再减一次。
    if "prompt_tokens" not in usage and "input_tokens" in usage:
        return UsageTokens(
            input_tokens=_positive_int(usage.get("input_tokens")),
            cache_read_tokens=_positive_int(usage.get("cache_read_input_tokens")),
            cache_write_tokens=_positive_int(usage.get("cache_creation_input_tokens")),
            output_tokens=_positive_int(usage.get("output_tokens")),
        )
    prompt_details = usage.get("prompt_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or {}
    cache_read = _positive_int(prompt_details.get("cached_tokens")) or _positive_int(
        usage.get("cache_read_input_tokens")
    )
    cache_write = _positive_int(usage.get("cache_creation_input_tokens")) or _positive_int(
        prompt_details.get("cache_creation_tokens")
    )
    reasoning = _positive_int(completion_details.get("reasoning_tokens"))
    return UsageTokens(
        input_tokens=max(_positive_int(usage.get("prompt_tokens")) - cache_read - cache_write, 0),
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        output_tokens=max(_positive_int(usage.get("completion_tokens")) - reasoning, 0),
        reasoning_tokens=reasoning,
    )


def has_usage(tokens: UsageTokens) -> bool:
    return any(tokens.model_dump().values())


def is_metered_call(tokens: UsageTokens, call_type: object, *, succeeded: bool) -> bool:
    """有用量即计量。按次收费的向量化与重排只有明确成功时才接受零 token。"""
    return has_usage(tokens) or (
        succeeded and call_type in ("embedding", "aembedding", "rerank", "arerank")
    )


class Reservation(BaseModel):
    """预扣时固化的计价上下文。仅由网关创建，不能带入可用余额或支付凭据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    tier: str = Field(min_length=1)
    created_ms: int = Field(ge=0)
    billing_tags: tuple[str, ...] = Field(default=(), max_length=23)
    budget_team_id: str | None = None
    plan_bucket_id: str | None = None
    plan_field: str | None = None
    point_holds: dict[str, int] | None = None
    addon_first: bool = False
    bundle: BundleEvidence | None = None


class UsageEvent(BaseModel):
    """一次调用结束（成功、失败或被内容安全截断）后产生的结算事件。"""

    model_config = ConfigDict(frozen=True)

    schema_version: int = 1
    call_id: str = Field(min_length=1, description="litellm_call_id，跟踪调用用，可能重复")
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
    reservation: Reservation | None = None
    price_version: int | None = Field(default=None, description="预扣时使用的价目表版本")
    succeeded: bool
    occurred_at: datetime
    duration_ms: int | None = Field(default=None, ge=0, le=2**32 - 1, description="调用耗时")
    first_byte_ms: int | None = Field(
        default=None, ge=0, le=2**32 - 1, description="流式响应首包耗时，未采集时为空"
    )
    usage_source: UsageSource = UsageSource.UPSTREAM
    employee_id: str | None = Field(default=None, description="部门令牌的持有员工")
    hold_id: str | None = Field(
        default=None, description="客户组织调用的预扣 id（网关生成），结算幂等键"
    )


CONTENT_STREAM = "content_events"
"""待留存的调用内容所在的 Valkey Stream（方案 5.13）。worker 加密写入对象存储后即删除消息。"""


class ContentRecord(BaseModel):
    """一次调用的请求与响应正文，留存 6 个月（ADR-0004）。

    request / response 取自 LiteLLM StandardLoggingPayload 的 messages / response，
    原样保存（已是可 JSON 序列化的结构）。超过插件体积上限时不带正文，只记录原始大小。
    """

    model_config = ConfigDict(frozen=True)

    schema_version: int = 1
    call_id: str = Field(min_length=1)
    principal_kind: PrincipalKind
    principal_id: str = Field(min_length=1)
    token_id: str
    project_id: str | None = None
    employee_id: str | None = None
    model: str
    succeeded: bool
    occurred_at: datetime
    request: Any = None
    response: Any = None
    error: str | None = None
    oversize_bytes: int | None = Field(
        default=None, description="正文超过上限被省略时的原始大小（字节）"
    )
