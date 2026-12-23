"""派生镜像入口。执行许可守卫，在官方 CLI 启动 ASGI 服务前装配客户身份校验。"""

import asyncio
import hmac
import os
import sys
from typing import Any

from gateway_ext.license_guard import enforce


async def require_screening() -> None:
    from gateway_ext.moderation import ModerationGate
    from gw_contracts.content_policy import KEY, PublishedContent
    from gw_contracts.valkey import connect

    gate = ModerationGate()
    if not gate.enabled or gate.fail_open:
        raise SystemExit("严格启动要求开启审核且故障时拒绝放行")
    try:
        async with asyncio.timeout(5), connect(os.environ["GATEWAY_VALKEY_URL"]) as client:
            raw = await client.get(KEY)
            if not raw:
                raise ValueError("未发布审核版本")
            record = PublishedContent.model_validate_json(raw)
    except Exception:
        raise SystemExit("严格启动无法核验共享审核版本") from None
    policy = record.policy
    if record.version <= 0 or policy.inbound == "off" or policy.outbound == "off":
        raise SystemExit("严格启动要求已发布双向审核")
    if policy.service and not os.getenv("GATEWAY_CONTENT_REVIEW_URL", "").startswith("https://"):
        raise SystemExit("缺少受信审核服务配置")


def install_budget_errors(app: Any) -> None:
    """仅保留代理认证阶段的预算分类，通用异常处理仍由 LiteLLM 执行。"""
    from litellm.proxy._types import ProxyException

    from gateway_ext.http_contract import current

    handler = app.exception_handlers[ProxyException]

    async def classify(request: Any, exc: ProxyException) -> Any:
        ctx = current.get()
        if (
            ctx is not None
            and not ctx.local_error
            and ctx.upstream_status is None
            and not ctx.attempts
            and exc.type == "budget_exceeded"
            and str(exc.code) == "429"
        ):
            ctx.local_error = ("budget_exceeded", "调用预算已用尽")
        return await handler(request, exc)

    app.add_exception_handler(ProxyException, classify)


def install_inference_tools(app: Any) -> None:
    """用户路由使用原令牌进入本进程 /v1/models 和推理栈。回调路由只承载管理操作。"""
    from fastapi import Depends, HTTPException, Request

    from gateway_ext import agent_bridge, batches

    async def direct_key(request: Request) -> None:
        values = request.headers.getlist("authorization")
        if len(values) != 1 or request.headers.getlist("x-api-key"):
            raise HTTPException(401, "请只提供一个网关令牌")
        scheme, _, token = values[0].partition(" ")
        if scheme.lower() != "bearer" or not token.startswith("sk-"):
            raise HTTPException(401, "请提供网关令牌")
        if hmac.compare_digest(token.encode(), os.environ.get("LITELLM_MASTER_KEY", "").encode()):
            raise HTTPException(403, "仅允许使用推理令牌")

    for router in (batches.endpoints(), agent_bridge.endpoints()):
        app.include_router(router, dependencies=[Depends(direct_key)])


def main() -> None:
    enforce()
    if os.getenv("GATEWAY_REQUIRE_CONTENT_POLICY", "").lower() in ("true", "on", "1"):
        asyncio.run(require_screening())
    # 此镜像按副本扩容。多进程/reload 会在子进程重新导入裸 ASGI 应用，绕过入口。
    args = sys.argv[1:]
    workers = os.getenv("NUM_WORKERS", os.getenv("DEFAULT_NUM_WORKERS_LITELLM_PROXY", "1"))
    for index, arg in enumerate(args):
        if arg == "--num_workers":
            workers = args[index + 1] if index + 1 < len(args) else ""
        if arg.startswith("--num_workers="):
            workers = arg.partition("=")[2]
    if workers != "1" or any(a in args for a in ("--reload", "--run_granian")):
        raise SystemExit("客户身份校验要求每个容器运行一个工作进程，请按副本扩容")
    from litellm.proxy.proxy_cli import run_server
    from litellm.proxy.proxy_server import app

    from gateway_ext.downstream import CustomerGate
    from gateway_ext.http_contract import InferenceContract
    from gateway_ext.publication import install

    install(app)
    install_inference_tools(app)
    install_budget_errors(app)
    from gateway_ext.chat_alias import ChatAlias

    app.add_middleware(CustomerGate)
    app.add_middleware(ChatAlias)
    app.add_middleware(InferenceContract)
    run_server()


if __name__ == "__main__":
    main()
