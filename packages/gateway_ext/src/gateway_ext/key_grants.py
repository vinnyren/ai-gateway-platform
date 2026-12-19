"""到期后即使核对进程尚未恢复原额度，推理请求也无法继续使用增额。"""

from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

from gateway_ext.billing import _reject


def check_grant(key: Any, data: dict[str, Any] | None = None) -> None:
    metadata = getattr(key, "metadata", None)
    policy = metadata.get("portal_policy") if isinstance(metadata, dict) else None
    if isinstance(policy, dict) and policy.get("pseudonym") is True and data is not None:
        # 只取认证元数据中的门户令牌 ID，避免把凭证摘要传给上游。
        token = metadata.get("token_id") if isinstance(metadata, dict) else None
        if not isinstance(token, str) or not token:
            raise _reject(403, "token_identity_missing", "缺少可信令牌身份")
        data["user"] = sha256(("portal:user:" + token).encode()).hexdigest()
    if not policy or "until" not in policy:
        return
    try:
        if datetime.fromisoformat(policy["until"]) > datetime.now(UTC):
            return
    except (ValueError, TypeError):
        pass
    raise _reject(429, "key_grant_expired", "临时增额到期，等待网关恢复原日预算")
