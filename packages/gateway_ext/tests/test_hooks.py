"""钩子把结算事件与内容分别发往两个流；pre-call 钩子按部门留存开关打标记。

输入形状取自 LiteLLM 1.113.3 实测：pre-call 钩子的 user_api_key_dict 带 team_metadata，
钩子写入 data["metadata"] 的字段在日志回调的 kwargs["litellm_params"]["metadata"] 中可读回。
"""

from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel

from gateway_ext.billing import Reserver
from gateway_ext.content import OPT_OUT_FIELD
from gateway_ext.hooks import GatewayHooks
from gateway_ext.publisher import StreamPublisher
from gw_contracts.events import ContentRecord, UsageEvent

INTERNAL_KEY = {"kind": "internal", "token_id": "tok-1", "department_id": "dep-1"}


class _Recorder(StreamPublisher):
    def __init__(self) -> None:
        super().__init__("unused", 1)
        self.events: list[BaseModel] = []

    async def publish(self, event: BaseModel) -> bool:
        self.events.append(event)
        return True


class _NoReserve(Reserver):
    """预扣另有 test_billing 覆盖；这里只验证留存与结算事件。"""

    async def reserve(
        self, user_api_key_dict: Any, data: dict[str, Any], *, input_only: bool = False
    ) -> None:
        return None

    async def release_unused(self, kwargs: dict[str, Any]) -> None:
        return None


def _hooks() -> tuple[GatewayHooks, _Recorder, _Recorder]:
    usage, content = _Recorder(), _Recorder()
    hooks = GatewayHooks(publisher=usage, content_publisher=content, reserver=_NoReserve())  # type: ignore[arg-type]
    return hooks, usage, content


def _kwargs(
    data: dict[str, Any] | None = None, key_meta: dict[str, Any] | None = None, **slo: Any
) -> dict[str, Any]:
    payload = {
        "id": "chatcmpl-1",
        "model_group": "fake-chat",
        "model_id": "chan-1",
        "status": "success",
        "endTime": 1797105245.4,
        "messages": [{"role": "user", "content": "hi"}],
        "response": {"choices": [{"message": {"content": "pong"}}]},
        "metadata": {
            "user_api_key_auth_metadata": INTERNAL_KEY if key_meta is None else key_meta,
            "usage_object": {"prompt_tokens": 10, "completion_tokens": 2},
        },
    } | slo
    metadata = (data or {}).get("metadata") or {}
    return {
        "litellm_call_id": "call-1",
        "litellm_params": {"metadata": metadata},
        "standard_logging_object": payload,
    }


async def _pre_call(
    hooks: GatewayHooks, team_metadata: dict[str, Any], data: dict[str, Any] | None = None
) -> dict[str, Any]:
    auth = SimpleNamespace(metadata=INTERNAL_KEY, team_metadata=team_metadata)
    return await hooks.async_pre_call_hook(auth, None, data or {"metadata": {}}, "completion")


async def test_success_and_failure_emit_usage_and_content() -> None:
    hooks, usage, content = _hooks()
    data = await _pre_call(hooks, {})
    await hooks.async_log_success_event(_kwargs(data), None, None, None)
    await hooks.async_log_failure_event(_kwargs(data, status="failure"), None, None, None)
    await hooks.async_log_success_event(_kwargs(data, key_meta={}), None, None, None)
    assert [e.succeeded for e in usage.events if isinstance(e, UsageEvent)] == [True, False]
    records = [e for e in content.events if isinstance(e, ContentRecord)]
    assert [r.succeeded for r in records] == [True, False]
    assert records[0].request == [{"role": "user", "content": "hi"}]


async def test_department_with_retention_off_emits_usage_only() -> None:
    hooks, usage, content = _hooks()
    data = await _pre_call(hooks, {"retain_content": False})
    await hooks.async_log_success_event(_kwargs(data), None, None, None)
    assert len(usage.events) == 1 and content.events == []


async def test_client_cannot_forge_opt_out() -> None:
    hooks, _, content = _hooks()
    forged = {"metadata": {OPT_OUT_FIELD: "guess"}}
    data = await _pre_call(hooks, {}, forged)
    assert OPT_OUT_FIELD not in data["metadata"]  # 客户端自带的字段被清除
    await hooks.async_log_success_event(_kwargs(forged), None, None, None)
    # 即使绕过 pre-call（如某些端点不走钩子），伪造的值也不被认可
    await hooks.async_log_success_event(
        _kwargs({"metadata": {OPT_OUT_FIELD: "guess"}}), None, None, None
    )
    assert len(content.events) == 2


async def test_customer_keys_ignore_retention_flag() -> None:
    hooks, _, content = _hooks()
    customer = {"kind": "customer", "token_id": "t", "gw_customer_org_id": "org-1"}
    auth = SimpleNamespace(metadata=customer, team_metadata={"retain_content": False})
    data = await hooks.async_pre_call_hook(auth, None, {"metadata": {}}, "completion")
    assert OPT_OUT_FIELD not in data["metadata"]
    await hooks.async_log_success_event(_kwargs(data, key_meta=customer), None, None, None)
    assert len(content.events) == 1


async def test_pre_call_hook_passes_data_through() -> None:
    hooks, _, _ = _hooks()
    data = {"model": "m", "messages": []}
    assert await hooks.async_pre_call_hook(None, None, data, "completion") is data


def test_instance_type() -> None:
    from gateway_ext.hooks import proxy_handler_instance

    assert isinstance(proxy_handler_instance, GatewayHooks)
