"""Langfuse 链路追踪：只发元数据，不发调用内容（方案 2「Langfuse 只收元数据与内容引用 ID」）。

在 config.yaml 中以 `litellm_settings.callbacks: gateway_ext.observability.langfuse_logger`
挂载，替代 LiteLLM 内置的 "langfuse_otel" 字符串回调；连接参数沿用 LiteLLM 的环境变量
LANGFUSE_OTEL_HOST（或 LANGFUSE_HOST）、LANGFUSE_PUBLIC_KEY、LANGFUSE_SECRET_KEY。

为什么不直接用 LiteLLM 的开关（P1 实测，LiteLLM 1.113.3）：
- OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false 只关掉 OTel 标准属性与
  raw_gen_ai_request 子 span，langfuse.observation.input / trace.input 仍带原文
- 请求 metadata 的 mask_input / mask_output 只作用于 trace 字段，observation 仍带原文
- 全局 turn_off_message_logging 会让所有回调都拿不到内容，内容留存因此失效
- 给单个回调设 message_logging=False 时，LiteLLM 会就地改写共享的 model_call_details，
  排在后面的回调（包括本平台的结算与内容留存回调）也只能拿到脱敏后的内容

做法：本子类把「剥离内容后的副本」交给父类，共享数据保持原样；同时关闭 OTel 内容捕获，
去掉父类直接读取原始请求的 raw_gen_ai_request 子 span。两者缺一都会泄露正文。
"""

import os
from types import SimpleNamespace
from typing import Any

# 父类在未配置地址时默认发往 Langfuse Cloud；本平台只用自托管实例，未配置即拒绝加载
if not (os.environ.get("LANGFUSE_OTEL_HOST") or os.environ.get("LANGFUSE_HOST")):
    raise RuntimeError(
        "gateway_ext.observability 需要 LANGFUSE_OTEL_HOST（或 LANGFUSE_HOST）指向自托管 Langfuse"
    )

# 必须在构造 logger 之前设置：父类在初始化时读取并缓存这个开关
os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "false"

from litellm.integrations.langfuse.langfuse_otel import LangfuseOtelLogger
from litellm.litellm_core_utils.redact_messages import (
    redacted_model_call_details_for_custom_logger,
    redacted_response_obj_for_custom_logger,
)

# 只用于触发 LiteLLM 的「按副本脱敏」辅助函数，不注册为回调
_OPTED_OUT = SimpleNamespace(message_logging=False)


def strip_content(kwargs: dict[str, Any], response_obj: Any) -> tuple[dict[str, Any], Any]:
    """返回去掉请求与响应内容的副本；入参不被修改。"""
    return (
        redacted_model_call_details_for_custom_logger(kwargs, _OPTED_OUT),  # type: ignore[arg-type]
        redacted_response_obj_for_custom_logger(response_obj, _OPTED_OUT),  # type: ignore[arg-type]
    )


def local_only(kwargs: dict[str, Any]) -> bool:
    """只根据代理的认证字段选路。客户流量拿不到 Team 策略时仅保留站内计量。"""
    customers: set[str] = set()
    enabled: set[str] = set()
    for field in ("standard_logging_object", "litellm_params"):
        info = kwargs.get(field)
        if not isinstance(info, dict):
            continue
        for key in ("metadata", "litellm_metadata"):
            meta = info.get(key)
            if not isinstance(meta, dict):
                continue
            auth = meta.get("user_api_key_auth_metadata")
            team = meta.get("user_api_key_team_metadata")
            if isinstance(auth, dict) and auth.get("gw_customer_org_id"):
                customers.add(str(auth["gw_customer_org_id"]))
            if isinstance(team, dict):
                if team.get("gw_local_traces_only") is True:
                    return True
                if team.get("gw_customer_org_id"):
                    customers.add(str(team["gw_customer_org_id"]))
                    if team.get("gw_local_traces_only") is False:
                        enabled.add(str(team["gw_customer_org_id"]))
    return len(customers) > 1 or bool(customers - enabled)


class ContentFreeLangfuseLogger(LangfuseOtelLogger):
    def log_success_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        if local_only(kwargs):
            return
        k, r = strip_content(kwargs, response_obj)
        super().log_success_event(k, r, start_time, end_time)

    def log_failure_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        if local_only(kwargs):
            return
        k, r = strip_content(kwargs, response_obj)
        super().log_failure_event(k, r, start_time, end_time)

    async def async_log_success_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        if local_only(kwargs):
            return
        k, r = strip_content(kwargs, response_obj)
        await super().async_log_success_event(k, r, start_time, end_time)

    async def async_log_failure_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        if local_only(kwargs):
            return
        k, r = strip_content(kwargs, response_obj)
        await super().async_log_failure_event(k, r, start_time, end_time)


langfuse_logger = ContentFreeLangfuseLogger(config=None, callback_name="langfuse_otel")
