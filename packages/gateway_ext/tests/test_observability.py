"""Langfuse 只收元数据：剥离内容的副本交给父类，共享数据保持原样。

端到端验证（真实 LiteLLM + 假 OTLP 收集器）在 deploy/litellm/smoke_test.sh 中。
"""

import copy
import os
from typing import Any

import litellm
from litellm.integrations.langfuse.langfuse_otel import LangfuseOtelLogger

from gateway_ext import observability
from gateway_ext.observability import ContentFreeLangfuseLogger, strip_content

SECRET = "SECRETPROMPT-7Q"


def _kwargs() -> dict[str, Any]:
    return {
        "messages": [{"role": "user", "content": SECRET}],
        "litellm_params": {"metadata": {"token_id": "tok-1"}},
        "standard_logging_object": {
            "messages": [{"role": "user", "content": SECRET}],
            "response": {"choices": [{"message": {"content": SECRET + "-reply"}}]},
            "metadata": {"user_api_key_auth_metadata": {"token_id": "tok-1"}},
            "response_cost": 0.1,
        },
    }


def _response() -> litellm.ModelResponse:
    return litellm.ModelResponse(
        choices=[{"message": {"role": "assistant", "content": SECRET + "-reply"}}]
    )


def test_otel_content_capture_disabled() -> None:
    assert os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] == "false"
    assert isinstance(observability.langfuse_logger, ContentFreeLangfuseLogger)


def test_strip_content_returns_redacted_copy_and_leaves_input_untouched() -> None:
    kwargs, response = _kwargs(), _response()
    original_kwargs, original_response = copy.deepcopy(kwargs), response.model_dump()
    stripped_kwargs, stripped_response = strip_content(kwargs, response)
    assert SECRET not in repr(stripped_kwargs)
    assert SECRET not in repr(stripped_response)
    assert stripped_kwargs["litellm_params"]["metadata"]["token_id"] == "tok-1"
    assert stripped_kwargs["standard_logging_object"]["response_cost"] == 0.1
    assert kwargs == original_kwargs
    assert response.model_dump() == original_response


async def test_parent_receives_only_stripped_content(monkeypatch: Any) -> None:
    seen: list[tuple[str, str]] = []

    async def capture_async(self: Any, kwargs: Any, response_obj: Any, *_: Any) -> None:
        seen.append((repr(kwargs), repr(response_obj)))

    def capture_sync(self: Any, kwargs: Any, response_obj: Any, *_: Any) -> None:
        seen.append((repr(kwargs), repr(response_obj)))

    for name in ("async_log_success_event", "async_log_failure_event"):
        monkeypatch.setattr(LangfuseOtelLogger, name, capture_async)
    for name in ("log_success_event", "log_failure_event"):
        monkeypatch.setattr(LangfuseOtelLogger, name, capture_sync)

    logger = observability.langfuse_logger
    kwargs = _kwargs()
    await logger.async_log_success_event(kwargs, _response(), None, None)
    await logger.async_log_failure_event(kwargs, _response(), None, None)
    logger.log_success_event(kwargs, _response(), None, None)
    logger.log_failure_event(kwargs, _response(), None, None)
    assert len(seen) == 4
    assert all(SECRET not in k and SECRET not in r for k, r in seen)
    assert kwargs["messages"][0]["content"] == SECRET  # 其他回调仍能拿到原文


async def test_team_log_routing_is_independent_of_accounting(monkeypatch: Any) -> None:
    def unexpected(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("退出的客户不能向 Langfuse 发送追踪")

    for name in (
        "log_success_event",
        "log_failure_event",
        "async_log_success_event",
        "async_log_failure_event",
    ):
        monkeypatch.setattr(LangfuseOtelLogger, name, unexpected)
    kwargs = _kwargs()
    kwargs["standard_logging_object"]["metadata"]["user_api_key_auth_metadata"][
        "gw_customer_org_id"
    ] = "example"
    assert observability.local_only(kwargs)
    metadata = kwargs["litellm_params"]["metadata"]
    team = {"gw_customer_org_id": "wrong", "gw_local_traces_only": False}
    metadata["user_api_key_team_metadata"] = team
    assert observability.local_only(kwargs)
    team["gw_customer_org_id"] = "example"
    assert not observability.local_only(kwargs)
    team["gw_local_traces_only"] = True
    logger = observability.langfuse_logger
    for method in (logger.async_log_success_event, logger.async_log_failure_event):
        await method(kwargs, _response(), None, None)
    for callback in (logger.log_success_event, logger.log_failure_event):
        callback(kwargs, _response(), None, None)
    assert kwargs["standard_logging_object"]["response_cost"] == 0.1


def test_refuses_to_load_without_self_hosted_endpoint(monkeypatch: Any) -> None:
    import importlib

    import pytest

    monkeypatch.delenv("LANGFUSE_OTEL_HOST", raising=False)
    monkeypatch.delenv("LANGFUSE_HOST", raising=False)
    with pytest.raises(RuntimeError, match="LANGFUSE_OTEL_HOST"):
        importlib.reload(observability)
