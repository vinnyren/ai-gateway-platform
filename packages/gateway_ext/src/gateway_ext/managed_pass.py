"""已登记认证透传的按次计量。只处理入口上下文和结算，不创建路由或连接。"""

import asyncio
import json
from contextvars import copy_context
from datetime import UTC, datetime
from typing import Any

from gateway_ext import routing_capacity
from gateway_ext.billing import Reserver, _reject
from gateway_ext.http_contract import RequestContext
from gateway_ext.publisher import UsagePublisher
from gateway_ext.trace import Trace
from gateway_ext.usage import build_usage_event, token_principal

CALL_TYPE = "pass_through_endpoint"


def billing_input(ctx: RequestContext, body: dict[str, Any]) -> dict[str, Any]:
    # 原生钩子拿到的字典会继续转发。来源和预扣必须保留在本地，
    # 即使调用方在正文里提供了同名字段，也只使用 ASGI 记录的来源。
    return {
        "model": "pass/" + ctx.pass_name,
        "litellm_call_id": ctx.request_id,
        "metadata": {"requester_ip_address": ctx.peer},
        "proxy_server_request": {"headers": {"x-forwarded-for": ctx.forwarded}},
        "input": json.dumps(
            {k: v for k, v in body.items() if k != "litellm_logging_obj"},
            ensure_ascii=False,
            default=lambda _: "",
        ),
    }


def authorize(auth: Any, body: dict[str, Any], ctx: RequestContext | None, call_type: str) -> None:
    if not ctx or not ctx.pass_name or call_type != CALL_TYPE or ctx.pass_finalize:
        raise _reject(403, "pass_unverified", "透传需要经过已登记的独立入口")
    meta = getattr(auth, "metadata", None)
    policy = meta.get("portal_policy") if isinstance(meta, dict) else None
    tags = policy.get("tags") if isinstance(policy, dict) else None
    if (
        not isinstance(meta, dict)
        or meta.get("kind") not in ("internal", "customer")
        or not token_principal(meta)
        or not isinstance(tags, list)
        or "pass." + ctx.pass_name not in tags
    ):
        raise _reject(403, "pass_not_allowed", "令牌未获此透传资源授权")
    if body.get("stream") or any(
        k in body
        for k in (
            "metadata",
            "litellm_metadata",
            "proxy_server_request",
            "litellm_call_id",
            "litellm_params",
            "api_base",
            "api_key",
            "custom_llm_provider",
        )
    ):
        raise _reject(
            400, "invalid_request_error", "认证透传仅接收非流式业务字段，请移除网关控制参数"
        )


def bind(
    ctx: RequestContext,
    auth: Any,
    data: dict[str, Any],
    trace: Trace | None,
    publisher: UsagePublisher,
    reserver: Reserver,
) -> None:
    # 不能依赖异步日志钩子透传任意元数据。只接受同一请求最终的 HTTP 状态。
    model = data["model"]
    channel = "pass-" + ctx.pass_name
    ctx.attempts = 1
    if trace:
        trace.deploy({"model_info": {"id": channel}, "model": model})
    owner = copy_context()  # 中间件与钩子可能位于不同任务，保留并发租约上下文。

    async def settle(success: bool) -> None:
        try:
            end = datetime.now(UTC).timestamp()
            kwargs = {
                "litellm_call_id": ctx.request_id,
                "litellm_params": {"metadata": data["metadata"]},
                "standard_logging_object": {
                    "id": ctx.request_id,
                    "status": "success" if success else "failure",
                    "call_type": "managed_pass",
                    "model_group": model,
                    "model_id": channel,
                    "startTime": end - (asyncio.get_running_loop().time() - ctx.started),
                    "endTime": end,
                    "metadata": {
                        "user_api_key_auth_metadata": auth.metadata,
                        "usage_object": {"prompt_tokens": 1 if success else 0},
                    },
                },
            }
            event = build_usage_event(kwargs)
            if event:
                await publisher.publish(event)
            else:
                await reserver.release_unused(kwargs)
        finally:
            if trace:
                trace.finish(
                    "complete" if success else "upstream", "" if success else "pass_failed"
                )
            await routing_capacity.release()

    async def finish(success: bool) -> None:
        await asyncio.shield(asyncio.create_task(settle(success), context=owner))

    ctx.pass_finalize = finish
