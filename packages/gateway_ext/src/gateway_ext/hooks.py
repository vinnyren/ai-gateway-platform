"""LiteLLM CustomLogger 钩子。

在 config.yaml 中以 `litellm_settings.callbacks: gateway_ext.hooks.proxy_handler_instance` 挂载。
已实现：
- 客户组织预扣（gateway_ext.billing）：额度不足、未开户、模型未上架、计费熔断时拒绝
- 结算事件（部门与客户组织令牌，经 Valkey Stream 发往 portal_worker）
- 内容留存：正文入队，worker 加密写入对象存储；部门可经审批关闭（gateway_ext.content）
- 内部实验模型硬过滤（gateway_ext.experiment，ADR-0018）：客户组织令牌请求 exp/ 模型一律拒绝
- 内容安全（gateway_ext.moderation）：客户组织输入同步审核；流式输出按句送审，截断时
  LiteLLM 不产生回调（PoC #9），由本钩子自报按已下发内容估算的结算事件与留存内容
- 来源 IP 白名单（gateway_ext.source_ip，方案 5.17）：令牌绑定的网段之外的调用方最先拒绝
"""

import logging
from datetime import UTC, datetime
from functools import partial
from typing import Any

from fastapi import APIRouter
from litellm.integrations.custom_logger import CustomLogger

from gateway_ext import experiment, routing, source_ip
from gateway_ext.billing import BILLING_FIELD, Reserver
from gateway_ext.content import MAX_BYTES, build_content_record, mark_retention
from gateway_ext.moderation import CONTENT_FILTER, ModerationGate
from gateway_ext.publisher import ContentPublisher, UsagePublisher
from gateway_ext.usage import build_usage_event, token_principal
from gw_contracts import metrics
from gw_contracts.events import ContentRecord, UsageEvent, UsageSource, UsageTokens

logger = logging.getLogger("gateway_ext.hooks")

# LiteLLM 导入本模块即挂载回调：此时开启指标端口（GW_METRICS_PORT，未设置则不开）
metrics.serve()


class GatewayHooks(CustomLogger):
    def __init__(
        self,
        publisher: UsagePublisher | None = None,
        content_publisher: ContentPublisher | None = None,
        reserver: Reserver | None = None,
        moderation: ModerationGate | None = None,
    ) -> None:
        super().__init__()
        self.publisher = publisher or UsagePublisher()
        self.content_publisher = content_publisher or ContentPublisher()
        self.reserver = reserver or Reserver()
        self.moderation = moderation or ModerationGate()

        self.proxy: Any = None

    async def async_setup_proxy(self) -> APIRouter:
        # 仅完整代理镜像安装了原生端点的依赖。这里复用其鉴权、分发、回调和异常处理。
        from litellm.proxy import proxy_server
        from litellm.proxy.rerank_endpoints.endpoints import rerank

        self.proxy = proxy_server
        return routing.rank_aliases(rerank)

    async def _emit(self, kwargs: dict[str, Any]) -> None:
        event = build_usage_event(kwargs)
        if event is not None:
            await self.publisher.publish(event)
        else:
            await self.reserver.release_unused(kwargs)
        record = build_content_record(kwargs)
        if record is not None:
            await self.content_publisher.publish(record)

    async def async_pre_call_hook(
        self,
        user_api_key_dict: Any,
        cache: Any,
        data: dict[str, Any],
        call_type: str,
    ) -> dict[str, Any]:
        source_ip.check(user_api_key_dict, data)  # 最先：来源 IP 不在令牌白名单内直接拒绝
        experiment.check(user_api_key_dict, data)  # 被拒的请求不审核、不预扣
        router = self.proxy.llm_router if self.proxy else None
        input_only = routing.check_request(router, data, call_type)
        mark_retention(user_api_key_dict, data)
        await self.moderation.check_input(user_api_key_dict, data)  # 先审核：被拒的请求不预扣
        if input_only:
            await self.reserver.reserve(user_api_key_dict, data, input_only=True)
        else:
            await self.reserver.reserve(user_api_key_dict, data)
        return data

    async def async_post_call_streaming_iterator_hook(
        self, user_api_key_dict: Any, response: Any, request_data: dict[str, Any]
    ) -> Any:
        truncated = partial(self._truncated, user_api_key_dict, request_data)
        async for chunk in self.moderation.stream(
            user_api_key_dict, response, request_data, truncated
        ):
            yield chunk

    async def async_post_call_success_hook(
        self, data: dict[str, Any], user_api_key_dict: Any, response: Any
    ) -> Any:
        await self.moderation.check_output(user_api_key_dict, data, response)
        return response

    async def _truncated(
        self,
        user_api_key_dict: Any,
        request_data: dict[str, Any],
        released: dict[int, str],
        channel: str,
    ) -> None:
        """流被内容安全截断：自报结算事件（usage 按已下发内容估算）与留存内容。

        若上游恰好在同一块结束、LiteLLM 也发了成功回调，两条结算事件带同一预扣 id，
        worker 按预扣 id 幂等结算，只记一次。
        """
        key_meta = getattr(user_api_key_dict, "metadata", None) or {}
        principal = token_principal(key_meta)
        if principal is None:
            return
        kind, principal_id = principal
        model = str(request_data.get("model") or "")
        call_id = str(request_data.get("litellm_call_id") or "")
        metadata = request_data.get("metadata") or {}
        stash = metadata.get(BILLING_FIELD) if isinstance(metadata, dict) else None
        stash = stash if isinstance(stash, dict) else {}
        output = "".join(released.values())
        now = datetime.now(UTC)
        try:
            usage = UsageTokens(
                input_tokens=routing.count_tokens(
                    model, messages=request_data.get("messages") or []
                ),
                output_tokens=routing.count_tokens(model, text=output),
            )
            version = stash.get("price_version")
            await self.publisher.publish(
                UsageEvent(
                    call_id=call_id or str(stash.get("hold_id") or ""),
                    principal_kind=kind,
                    principal_id=principal_id,
                    token_id=str(key_meta["token_id"]),
                    project_id=key_meta.get("project_id"),
                    employee_id=key_meta.get("employee_id"),
                    model=model,
                    channel_id=channel,
                    usage=usage,
                    succeeded=False,
                    occurred_at=now,
                    usage_source=UsageSource.ESTIMATED,
                    hold_id=str(stash["hold_id"]) if stash.get("hold_id") else None,
                    price_version=version if isinstance(version, int) else None,
                )
            )
            record = ContentRecord(
                call_id=call_id or "truncated",
                principal_kind=kind,
                principal_id=principal_id,
                token_id=str(key_meta["token_id"]),
                project_id=key_meta.get("project_id"),
                employee_id=key_meta.get("employee_id"),
                model=model,
                succeeded=False,
                occurred_at=now,
                request=request_data.get("messages"),
                response={
                    "choices": [
                        {"index": i, "message": {"content": text}, "finish_reason": CONTENT_FILTER}
                        for i, text in sorted(released.items())
                    ]
                },
                error=CONTENT_FILTER,
            )
            size = len(record.model_dump_json())
            if size > MAX_BYTES:
                record = record.model_copy(
                    update={"request": None, "response": None, "oversize_bytes": size}
                )
            await self.content_publisher.publish(record)
        except Exception:
            # 不能影响已经下发的截断信号；预扣到期后 worker 兜底释放（方案 5.5）
            logger.exception("failed to report truncated call %s", call_id)

    async def async_log_success_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        await self._emit(kwargs)

    async def async_log_failure_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        # 有 usage 即计费（失败、断连的调用也可能有 usage，PoC #3）；请求正文已发出，同样留存
        await self._emit(kwargs)


proxy_handler_instance = GatewayHooks()
