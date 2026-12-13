"""从 LiteLLM 回调参数构建结算事件（方案 5.5）。

只读 StandardLoggingPayload（kwargs["standard_logging_object"]），它是 LiteLLM 给日志
回调的稳定结构。字段来源由 P1 实测确认：
- 令牌 metadata：metadata.user_api_key_auth_metadata（门户签发 key 时写入）
- 模型 / 渠道：model_group / model_id（即 model_info.id）
- 用量：metadata.usage_object；prompt_tokens 含缓存，completion_tokens 含推理
- 成本：response_cost（按 model_info 中注册的渠道成本价计算）
"""

from datetime import UTC, datetime
from typing import Any

from gateway_ext.billing import billing_stash
from gw_contracts.events import PrincipalKind, UsageEvent, UsageTokens


def _int(value: object) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def normalize_usage(usage: dict[str, Any]) -> UsageTokens:
    """把 OpenAI 形状的 usage 归一化为互不重叠的字段（见 gw_domain.pricing.Usage）。"""
    prompt_details = usage.get("prompt_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or {}
    cache_read = _int(prompt_details.get("cached_tokens")) or _int(
        usage.get("cache_read_input_tokens")
    )
    cache_write = _int(usage.get("cache_creation_input_tokens")) or _int(
        prompt_details.get("cache_creation_tokens")
    )
    reasoning = _int(completion_details.get("reasoning_tokens"))
    return UsageTokens(
        input_tokens=max(_int(usage.get("prompt_tokens")) - cache_read - cache_write, 0),
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        output_tokens=max(_int(usage.get("completion_tokens")) - reasoning, 0),
        reasoning_tokens=reasoning,
    )


def _has_usage(tokens: UsageTokens) -> bool:
    return any(tokens.model_dump().values())


def token_principal(key_meta: dict[str, Any]) -> tuple[PrincipalKind, str] | None:
    """门户签发 key 时写入的 metadata → 令牌归属主体；不是门户签发的 key 返回 None。"""
    if not key_meta.get("token_id"):
        return None
    if key_meta.get("kind") == "internal":
        principal_id = key_meta.get("department_id")
        kind = PrincipalKind.DEPARTMENT
    else:
        principal_id = key_meta.get("customer_org_id")
        kind = PrincipalKind.CUSTOMER_ORG
    return (kind, str(principal_id)) if principal_id else None


def build_usage_event(kwargs: dict[str, Any]) -> UsageEvent | None:
    """返回结算事件；非门户签发的 key（如 master key）或没有任何用量的调用返回 None。"""
    payload = kwargs.get("standard_logging_object")
    if not isinstance(payload, dict):
        return None
    metadata = payload.get("metadata") or {}
    key_meta = metadata.get("user_api_key_auth_metadata") or {}
    principal = token_principal(key_meta)
    if principal is None:
        return None
    principal_kind, principal_id = principal

    tokens = normalize_usage(metadata.get("usage_object") or {})
    if not _has_usage(tokens):  # 有 usage 即计费，包括失败与断连的调用；没有则无事可记
        return None

    end_time = payload.get("endTime")
    occurred_at = (
        datetime.fromtimestamp(end_time, UTC)
        if isinstance(end_time, int | float)
        else datetime.now(UTC)
    )
    cost = payload.get("response_cost")
    stash = billing_stash(kwargs) if principal_kind is PrincipalKind.CUSTOMER_ORG else {}
    version = stash.get("price_version")
    return UsageEvent(
        call_id=str(kwargs.get("litellm_call_id") or payload["id"]),
        principal_kind=principal_kind,
        principal_id=principal_id,
        token_id=str(key_meta["token_id"]),
        project_id=key_meta.get("project_id"),
        employee_id=key_meta.get("employee_id"),
        model=str(payload.get("model_group") or payload.get("model") or ""),
        channel_id=str(payload.get("model_id") or ""),
        usage=tokens,
        response_cost=float(cost) if isinstance(cost, int | float) else None,
        succeeded=payload.get("status") == "success",
        occurred_at=occurred_at,
        hold_id=str(stash["hold_id"]) if stash.get("hold_id") else None,
        price_version=version if isinstance(version, int) else None,
    )
