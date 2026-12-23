"""同一部署内切换上游版本。抽样仅做一次，不根据请求体、调用号或客户端标签放量。"""

from contextvars import ContextVar
from secrets import randbelow
from typing import Any

from gateway_ext.usage import token_principal

_cohort: ContextVar[tuple[str, int] | None] = ContextVar("release_cohort", default=None)


def assign(auth: Any) -> None:
    key = getattr(auth, "metadata", None)
    owner = token_principal(key) if isinstance(key, dict) else None
    _cohort.set((f"{owner[0].value}:{owner[1]}", randbelow(100)) if owner else None)


def select_version(kwargs: dict[str, Any], router: Any) -> None:
    owner = _cohort.get()
    info = kwargs.get("model_info")
    if owner is None or not isinstance(info, dict) or not info.get("gw_model_kind"):
        return
    release = info.get("gw_release")
    if not isinstance(release, dict) or release.get("stage") not in ("group", "canary"):
        return
    # 即使第三方端点未执行门户的模型校验，也不能直接使用请求体里的 model_info。
    if router is None or not info.get("id"):
        return
    meta = next(
        (
            value
            for key in ("metadata", "litellm_metadata")
            if isinstance(value := kwargs.get(key), dict) and value.get("model_info") == info
        ),
        {},
    )
    alias = meta.get("model_group")
    if not isinstance(alias, str):
        return
    if not any(
        (d.get("model_info") or {}).get("id") == info["id"]
        and (d.get("model_info") or {}).get("gw_release") == release
        and (d.get("litellm_params") or {}).get("model") == kwargs.get("model")
        for d in router.registry().deployments(model_name=alias) or ()
    ):
        return
    model, candidate = kwargs.get("model"), release.get("candidate")
    if not isinstance(model, str) or not isinstance(candidate, str):
        return
    if candidate.partition("/")[0] != model.partition("/")[0] or "/" not in candidate:
        return
    percent = release.get("percent")
    canary = (
        release["stage"] == "canary"
        and type(percent) is int
        and 1 <= percent <= 10
        and owner[1] < percent
    )
    if owner[0] == release.get("test_group") or canary:
        kwargs["model"] = candidate
