"""LiteLLM CustomLogger 钩子。

在 config.yaml 中以 `litellm_settings.callbacks: gateway_ext.hooks.proxy_handler_instance` 挂载。
已实现：结算事件（部门与客户组织令牌，经 Valkey Stream 发往 portal_worker）。
待实现：预扣、内容安全、内容留存（方案 5.4、5.12、5.13）。
"""

from typing import Any

from litellm.integrations.custom_logger import CustomLogger

from gateway_ext.publisher import UsagePublisher
from gateway_ext.usage import build_usage_event


class GatewayHooks(CustomLogger):
    def __init__(self, publisher: UsagePublisher | None = None) -> None:
        super().__init__()
        self.publisher = publisher or UsagePublisher()

    async def _emit_usage(self, kwargs: dict[str, Any]) -> None:
        event = build_usage_event(kwargs)
        if event is not None:
            await self.publisher.publish(event)

    async def async_pre_call_hook(
        self,
        user_api_key_dict: Any,
        cache: Any,
        data: dict[str, Any],
        call_type: str,
    ) -> dict[str, Any]:
        # TODO(P0 PoC #1/#4)：读取令牌 metadata，CIDR 校验，输入内容安全，Valkey 预扣
        return data

    async def async_log_success_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        # TODO(内容留存)：内容入队
        await self._emit_usage(kwargs)

    async def async_log_failure_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        # 有 usage 即计费（失败、断连的调用也可能有 usage，PoC #3）
        await self._emit_usage(kwargs)


proxy_handler_instance = GatewayHooks()
