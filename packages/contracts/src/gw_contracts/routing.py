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
ROUTER_REVISION = "gw:router:refresh"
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


ADVANCED_CACHE = ("s3", "gcs", "redis-semantic", "valkey-semantic", "qdrant-semantic")
CACHE_STATE = ("type", "mode", "ttl", "max_messages", "namespace", "supported_call_types")


def cache_profiles(data: object) -> dict[str, dict[str, Any]]:
    """部署受信清单，仅允许桶名、索引和模型标识。密钥与后端地址由网关运行环境提供。"""
    import re

    result: dict[str, dict[str, Any]] = {}
    if not isinstance(data, dict):
        return result
    for backend in ADVANCED_CACHE:
        params = data.get(backend)
        if not isinstance(params, dict):
            continue
        store = params.get("store")
        if not isinstance(store, str) or not re.fullmatch("[a-z0-9][a-z0-9._-]{2,62}", store):
            continue
        if backend in ("s3", "gcs"):
            if set(params) == {"store"}:
                result[backend] = {"store": store}
            continue
        model = params.get("model")
        fields = {"store", "model"}
        if backend == "qdrant-semantic":
            fields.add("dimensions")
            size = params.get("dimensions")
            if type(size) is not int or not 1 <= size <= 65536:
                continue
        if (
            set(params) == fields
            and isinstance(model, str)
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{1,100}", model)
            and ".." not in model
        ):
            result[backend] = params.copy()
    return result


def cache_params(name: str, profile: dict[str, Any], similarity: int) -> dict[str, Any]:
    if name in ("s3", "gcs"):
        return {name + "_bucket_name": profile["store"], name + "_path": "gateway"}
    provider = name.split("-")[0]
    settings = {
        "similarity_threshold": similarity / 100,
        "semantic_cache_scope": "end_user",
        provider + "_semantic_cache_embedding_model": profile["model"],
    }
    if provider == "qdrant":
        settings.update(
            qdrant_collection_name=profile["store"],
            qdrant_semantic_cache_vector_size=profile["dimensions"],
        )
    else:
        settings[provider + "_semantic_cache_index_name"] = profile["store"]
    return settings
