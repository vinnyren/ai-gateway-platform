"""外部内容审核按部署白名单调用。客户端无法指定目标，命中不存正文。"""

import os
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, StrictBool

from gw_contracts.content_policy import KEY, ContentPolicy, PublishedContent
from gw_contracts.moderation import ModerationResult, ModerationUnavailable, Stage


class ServiceResult(BaseModel):
    blocked: StrictBool


async def screen_remote(value: str, stage: Stage) -> bool:
    url = os.getenv("GATEWAY_CONTENT_REVIEW_URL", "")
    parts = urlparse(url)
    if parts.scheme != "https" and not (
        parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError("未配置可用的内容审核服务")
    token = os.getenv("GATEWAY_CONTENT_REVIEW_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
        response = await client.post(
            url, json={"stage": stage.value, "text": value}, headers=headers
        )
        response.raise_for_status()
        return ServiceResult.model_validate(response.json()).blocked


async def snapshot(client: Any) -> ContentPolicy:
    try:
        raw = await client.get(KEY)
        require = os.getenv("GATEWAY_REQUIRE_CONTENT_POLICY", "").lower() in ("true", "on", "1")
        policy = PublishedContent.model_validate_json(raw).policy if raw else ContentPolicy()
        if require and (policy.inbound == "off" or policy.outbound == "off"):
            raise ModerationUnavailable("缺少强制审核策略")
        return policy
    except Exception as exc:
        raise ModerationUnavailable("无法核对审核版本") from exc


async def screen(policy: ContentPolicy, value: str, stage: Stage) -> ModerationResult | None:
    mode = policy.inbound if stage == Stage.INPUT else policy.outbound
    if mode == "off" or not value.strip():
        return None
    labels = policy.labels(value)
    external = False
    if policy.service:
        try:
            external = await screen_remote(value, stage)
        except Exception as exc:
            if policy.unavailable == "block":
                raise ModerationUnavailable("内容审核服务异常") from exc
            if not labels:
                return ModerationResult(
                    blocked=False, labels=("外部服务降级",), provider="guard:log"
                )
        if external:
            labels.append("外部审核")
    if not labels:
        return None
    return ModerationResult(
        blocked=mode == "block",
        labels=tuple(labels),
        provider="guard:whole" if external and mode == "mask" else "guard:" + mode,
    )


def replace_text(value: Any, policy: ContentPolicy, whole: bool = False) -> Any:
    if isinstance(value, str):
        return "[内容已隐藏]" if whole else policy.mask(value)
    if isinstance(value, list):
        return [replace_text(v, policy, whole) for v in value]
    if isinstance(value, dict):
        return {
            k: replace_text(v, policy, whole) if k in TEXT_FIELDS else v for k, v in value.items()
        }
    return value


TEXT_FIELDS = {
    "messages",
    "tools",
    "functions",
    "prompt",
    "input",
    "system",
    "query",
    "documents",
    "instruction",
    "instructions",
    "text",
    "content",
    "tool_calls",
    "function_call",
    "arguments",
    "function",
    "description",
    "output",
}
