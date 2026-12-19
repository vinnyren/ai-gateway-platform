"""到期后即使核对进程尚未恢复原额度，推理请求也无法继续使用增额。"""

from datetime import UTC, datetime
from typing import Any

from gateway_ext.billing import _reject


def check_grant(key: Any) -> None:
    metadata = getattr(key, "metadata", None)
    policy = metadata.get("portal_policy") if isinstance(metadata, dict) else None
    if not policy or "until" not in policy:
        return
    try:
        if datetime.fromisoformat(policy["until"]) > datetime.now(UTC):
            return
    except (ValueError, TypeError):
        pass
    raise _reject(429, "key_grant_expired", "临时增额到期，等待网关恢复原日预算")
