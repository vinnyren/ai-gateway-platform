"""内部实验模型的运行时硬过滤（ADR-0018 第 3 道）。

不依赖 LiteLLM 授权配置是否正确：只要请求的模型是 exp/ 开头、而 key 或 team 带有任何客户组织标记，
就在 pre-call 拒绝。门户签发的客户组织 key 的 metadata.kind 恒为 customer、team metadata.kind
恒为 customer，并带 customer_org_id。
"""

from typing import Any

from gateway_ext.billing import _reject
from gw_contracts.events import CUSTOMER_ORG_FIELD
from gw_domain.catalog import is_experiment_model


def _is_customer(meta: Any) -> bool:
    return isinstance(meta, dict) and (
        meta.get("kind") == "customer" or bool(meta.get(CUSTOMER_ORG_FIELD))
    )


def requested_models(data: dict[str, Any]) -> list[str]:
    """请求里点名的模型：主模型与客户端自带的 fallbacks（都可能把请求带到实验模型）。"""
    models = [str(data.get("model") or "")]
    fallbacks = data.get("fallbacks")
    if isinstance(fallbacks, list):
        for item in fallbacks:
            if isinstance(item, str):
                models.append(item)
            elif isinstance(item, dict):  # {"<模型>": ["<备选>", ...]}
                for name, targets in item.items():
                    models.append(str(name))
                    if isinstance(targets, list):
                        models.extend(str(t) for t in targets if isinstance(t, str))
    return models


def check(user_api_key_dict: Any, data: dict[str, Any]) -> None:
    if not any(is_experiment_model(m) for m in requested_models(data)):
        return
    key_meta = getattr(user_api_key_dict, "metadata", None)
    team_meta = getattr(user_api_key_dict, "team_metadata", None)
    if _is_customer(key_meta) or _is_customer(team_meta):
        raise _reject(403, "model_not_allowed", "该模型仅限内部实验，不对客户组织开放")
