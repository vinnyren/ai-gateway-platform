"""LiteLLM CustomLogger 钩子。

在 config.yaml 中以 `litellm_settings.callbacks: gateway_ext.hooks.proxy_handler_instance` 挂载。
P0 阶段只搭骨架：预扣、内容安全、结算事件将在 PoC 验证钩子行为后实现（方案 13.1）。
"""

from typing import Any

from litellm.integrations.custom_logger import CustomLogger


class GatewayHooks(CustomLogger):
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
        # TODO(P0 PoC #2)：归一化 usage，XADD usage_events，内容入队
        return None

    async def async_log_failure_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        # TODO(P0 PoC #3)：有 usage 即计费
        return None


proxy_handler_instance = GatewayHooks()
