"""路由进程回读协议。只传各受管字段的摘要，绝不返回连接信息、模型参数和响应内容。"""

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

RUNTIME_FIELDS = (
    "routing_strategy",
    "routing_strategy_args",
    "routing_groups",
    "allowed_fails",
    "cooldown_time",
    "num_retries",
    "timeout",
    "retry_after",
    "fallbacks",
    "context_window_fallbacks",
    "content_policy_fallbacks",
    "retry_policy",
    "model_group_retry_policy",
    "enable_weighted_failover",
)
CACHE_PREFIX = "gw-exact-v1-"


def _normalize(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _normalize(value.model_dump(exclude_none=True))
    if isinstance(value, Mapping):
        return {k: _normalize(v) for k, v in value.items() if v is not None}
    if isinstance(value, list | tuple):
        return [_normalize(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def fingerprint(value: Any) -> str:
    payload = json.dumps(_normalize(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()
