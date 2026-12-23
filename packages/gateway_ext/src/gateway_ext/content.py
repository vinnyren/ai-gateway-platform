"""调用内容留存（方案 5.13、ADR-0004、ADR-0016）：回调把正文入队，worker 加密写入对象存储。

留存范围：
- 客户组织令牌：默认全量，双人批准后按组织限期采样
- 部门令牌：默认留存；部门经审批关闭后，其 LiteLLM team metadata 带 ``retain_content: false``

日志回调拿不到 team metadata，所以由 pre-call 钩子读取并把「不留存」标记写进请求 metadata，
回调再读回。客户端也能在请求里写 metadata，因此标记值是本进程启动时生成的随机数，
客户端无法伪造；读不到有效标记一律按留存处理（宁可多留，不可漏留）。
"""

import hmac
import os
import secrets
from datetime import UTC, datetime
from typing import Any

from gateway_ext.usage import token_principal
from gw_contracts.events import CUSTOMER_ORG_FIELD, ContentRecord, PrincipalKind

OPT_OUT_FIELD = "gw_content_opt_out"
_OPT_OUT_TOKEN = secrets.token_hex(16)
_METADATA_FIELDS = ("metadata", "litellm_metadata")

# 单条内容的体积上限（JSON 字节）。超出时只记大小不带正文：Valkey 消息不宜过大
MAX_BYTES = int(os.environ.get("GATEWAY_CONTENT_MAX_BYTES", str(4 * 1024 * 1024)))


def mark_retention(user_api_key_dict: Any, data: dict[str, Any]) -> None:
    """pre-call 钩子调用：清除客户端自带的同名字段，部门关闭留存时写入本进程的标记。"""
    for field in _METADATA_FIELDS:
        metadata = data.get(field)
        if isinstance(metadata, dict):
            metadata.pop(OPT_OUT_FIELD, None)
    key_meta = getattr(user_api_key_dict, "metadata", None) or {}
    team_meta = getattr(user_api_key_dict, "team_metadata", None) or {}
    if key_meta.get("kind") == "customer":
        org = key_meta.get(CUSTOMER_ORG_FIELD)
        if (
            not org
            or org != team_meta.get(CUSTOMER_ORG_FIELD)
            or team_meta.get("kind") != "customer"
        ):
            return
        try:
            until = datetime.fromisoformat(team_meta["gw_sample_until"])
            if until <= datetime.now(UTC):
                return
        except (KeyError, TypeError, ValueError, OverflowError):
            return
        value = team_meta.get("gw_sample_percent")
        if type(value) is not int or not 1 <= value < 100 or secrets.randbelow(100) < value:
            return
        for name in _METADATA_FIELDS:
            if name == "metadata" or isinstance(data.get(name), dict):
                data.setdefault(name, {})[OPT_OUT_FIELD] = _customer_marker(str(org))
        return
    if key_meta.get("kind") != "internal":
        return
    # 仅信任鉴权得到的 Team 配置。一次调用只在进入时抽样，客户端元数据不可覆盖。
    percent = team_meta.get("content_sample_percent", 100)
    if (
        team_meta.get("retain_content") is not False
        and type(percent) is int
        and 1 <= percent <= 100
        and (percent == 100 or secrets.randbelow(100) < percent)
    ):
        return
    data.setdefault("metadata", {})[OPT_OUT_FIELD] = _OPT_OUT_TOKEN
    if isinstance(data.get("litellm_metadata"), dict):
        data["litellm_metadata"][OPT_OUT_FIELD] = _OPT_OUT_TOKEN


def _customer_marker(org: str) -> str:
    return hmac.digest(_OPT_OUT_TOKEN.encode(), org.encode(), "sha256").hex()


def opted_out(kwargs: dict[str, Any]) -> bool:
    metadata = (kwargs.get("litellm_params") or {}).get("metadata") or {}
    marker = metadata.get(OPT_OUT_FIELD)
    return isinstance(marker, str) and hmac.compare_digest(marker, _OPT_OUT_TOKEN)


def build_content_record(
    kwargs: dict[str, Any], max_bytes: int = MAX_BYTES
) -> ContentRecord | None:
    """返回待留存的内容；非门户签发的 key（如 master key）或部门已关闭留存时返回 None。"""
    payload = kwargs.get("standard_logging_object")
    if not isinstance(payload, dict):
        return None
    key_meta = (payload.get("metadata") or {}).get("user_api_key_auth_metadata") or {}
    principal = token_principal(key_meta)
    if principal is None:
        return None
    kind, principal_id = principal
    if kind == PrincipalKind.DEPARTMENT and opted_out(kwargs):
        return None

    if kind == PrincipalKind.CUSTOMER_ORG:
        marker = ((kwargs.get("litellm_params") or {}).get("metadata") or {}).get(OPT_OUT_FIELD)
        if isinstance(marker, str) and hmac.compare_digest(
            marker.encode(), _customer_marker(principal_id).encode()
        ):
            return None
    end_time = payload.get("endTime")
    request = payload.get("messages")
    if payload.get("call_type") in ("rerank", "arerank") and "documents" in kwargs:
        # 1.113.3 的 messages 仅含 query。按白名单补齐候选文档，禁止写入凭证或头。
        request = {
            key: kwargs[key]
            for key in ("query", "documents", "top_n", "instruction")
            if key in kwargs
        }
    record = ContentRecord(
        call_id=str(kwargs.get("litellm_call_id") or payload["id"]),
        principal_kind=kind,
        principal_id=principal_id,
        token_id=str(key_meta["token_id"]),
        project_id=key_meta.get("project_id"),
        employee_id=key_meta.get("employee_id"),
        model=str(payload.get("model_group") or payload.get("model") or ""),
        succeeded=payload.get("status") == "success",
        occurred_at=(
            datetime.fromtimestamp(end_time, UTC)
            if isinstance(end_time, int | float)
            else datetime.now(UTC)
        ),
        request=request,
        response=payload.get("response") or None,
        error=payload.get("error_str"),
    )
    size = len(record.model_dump_json())
    if size > max_bytes:
        record = record.model_copy(
            update={"request": None, "response": None, "oversize_bytes": size}
        )
    return record
