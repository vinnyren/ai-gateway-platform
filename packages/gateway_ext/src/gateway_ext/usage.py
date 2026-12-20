"""从 LiteLLM 回调参数构建结算事件（方案 5.5）。

预扣号和价目版本取自 pre-call 写入的 metadata。计量字段取自 LiteLLM 日志回调的
StandardLoggingPayload（kwargs["standard_logging_object"]）。字段来源由 P1 实测确认：
- 令牌 metadata：metadata.user_api_key_auth_metadata（门户签发 key 时写入）
- 模型 / 渠道：model_group / model_id（即 model_info.id）
- 用量：metadata.usage_object；prompt_tokens 含缓存，completion_tokens 含推理
- 成本：response_cost（按 model_info 中注册的渠道成本价计算）
"""

from datetime import UTC, datetime
from typing import Any

from gateway_ext import media_meter
from gateway_ext.billing import billing_stash
from gw_contracts.events import (
    CUSTOMER_ORG_FIELD,
    PrincipalKind,
    UsageEvent,
    UsageSource,
    UsageTokens,
    is_metered_call,
    normalize_usage,
)

__all__ = ["build_usage_event", "normalize_usage", "token_principal"]


def token_principal(key_meta: dict[str, Any]) -> tuple[PrincipalKind, str] | None:
    """门户签发 key 时写入的 metadata → 令牌归属主体；不是门户签发的 key 返回 None。"""
    if not key_meta.get("token_id"):
        return None
    if key_meta.get("kind") == "internal":
        principal_id = key_meta.get("department_id")
        kind = PrincipalKind.DEPARTMENT
    else:
        principal_id = key_meta.get(CUSTOMER_ORG_FIELD)
        kind = PrincipalKind.CUSTOMER_ORG
    return (kind, str(principal_id)) if principal_id else None


def _timestamp(value: object) -> float | None:
    # 日志字段异常不应阻塞计量。只接受 Unix 秒数，拒绝布尔、NaN 和越界值。
    if isinstance(value, int | float) and not isinstance(value, bool) and 0 < value < 2**34:
        return float(value)
    return None


def build_usage_event(kwargs: dict[str, Any], response: Any = None) -> UsageEvent | None:
    """返回结算事件；非门户签发的 key 或不可计量的调用返回 None。"""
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
    succeeded = payload.get("status") == "success"
    # 整个响应来自网关缓存时，仅按本次输入的缓存读取价收费，不重复收取生成费用。
    # 只读取适配器日志字段，用户提交的 metadata 或上游提示词缓存不代表完整响应命中。
    cached = succeeded and payload.get("cache_hit") is True
    stash = billing_stash(kwargs)
    source = UsageSource.UPSTREAM
    if cached:
        current_input = stash.get("semantic_tokens")
        if type(current_input) is int and current_input > 0:
            tokens = UsageTokens(cache_read_tokens=current_input)
            source = UsageSource.ESTIMATED
        else:
            tokens = UsageTokens(
                cache_read_tokens=tokens.input_tokens
                + tokens.cache_read_tokens
                + tokens.cache_write_tokens
            )
    if mode := media_meter.MODES.get(str(payload.get("call_type"))):
        quantity = media_meter.units(kwargs.get("litellm_params") or {})
        if not succeeded or not quantity:
            return None
        if mode == "image_generation":
            quantity = media_meter.image_count(response, quantity)
        tokens = UsageTokens(input_tokens=quantity)
    if not is_metered_call(tokens, payload.get("call_type"), succeeded=succeeded):
        return None

    start = _timestamp(payload.get("startTime"))
    end = _timestamp(payload.get("endTime"))
    occurred_at = datetime.fromtimestamp(end, UTC) if end is not None else datetime.now(UTC)
    duration_ms = first_byte_ms = None
    if start is not None and end is not None and 0 <= (end - start) * 1000 < 2**32 - 1:
        duration_ms = round((end - start) * 1000)
        first = _timestamp(payload.get("completionStartTime"))
        # LiteLLM 缺少流式首包时间时以结束时间填充，不能将其计入首包样本。
        if payload.get("stream") is True and first is not None and start <= first < end:
            first_byte_ms = round((first - start) * 1000)
    cost = 0 if cached else payload.get("response_cost")
    hold_id = stash.get("hold_id") if principal_kind is PrincipalKind.CUSTOMER_ORG else None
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
        usage_source=source,
        response_cost=float(cost) if isinstance(cost, int | float) else None,
        succeeded=succeeded,
        occurred_at=occurred_at,
        duration_ms=duration_ms,
        first_byte_ms=first_byte_ms,
        hold_id=str(hold_id) if hold_id else None,
        price_version=version if isinstance(version, int) else None,
        reservation=stash.get("reservation") if stash.get("hold_id") else None,
    )
