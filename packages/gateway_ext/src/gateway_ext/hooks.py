"""LiteLLM CustomLogger 钩子。

在 config.yaml 中以 `litellm_settings.callbacks: gateway_ext.hooks.proxy_handler_instance` 挂载。
已实现：
- 结算事件（部门与客户组织令牌，经 Valkey Stream 发往 portal_worker）
- 内容留存：正文入队，worker 加密写入对象存储；部门可经审批关闭（gateway_ext.content）
待实现：预扣、内容安全（方案 5.4、5.12）。
"""

from typing import Any

from litellm.integrations.custom_logger import CustomLogger

from gateway_ext.content import build_content_record, mark_retention
from gateway_ext.publisher import ContentPublisher, UsagePublisher
from gateway_ext.usage import build_usage_event


class GatewayHooks(CustomLogger):
    def __init__(
        self,
        publisher: UsagePublisher | None = None,
        content_publisher: ContentPublisher | None = None,
    ) -> None:
        super().__init__()
        self.publisher = publisher or UsagePublisher()
        self.content_publisher = content_publisher or ContentPublisher()

    async def _emit(self, kwargs: dict[str, Any]) -> None:
        event = build_usage_event(kwargs)
        if event is not None:
            await self.publisher.publish(event)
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
        # TODO(P2)：CIDR 校验，输入内容安全，Valkey 预扣
        mark_retention(user_api_key_dict, data)
        return data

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
