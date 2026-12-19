"""真实预扣前入口。只为已批准的入口模型应用护栏。"""

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from litellm.proxy._types import ProxyException

from gateway_ext import moderation
from gateway_ext.hooks import GatewayHooks
from gateway_ext.moderation import ModerationGate
from gw_contracts.lens_guard import GUARDS, LensGuard, LensRules
from gw_contracts.request_trace import RequestTrace

CUSTOMER = {"token_id": "t", "kind": "customer", "gw_customer_org_id": "c"}
INTERNAL = {"token_id": "t", "kind": "internal", "department_id": "d"}


@pytest.mark.parametrize("key", [CUSTOMER, INTERNAL])
async def test_enforce_before_hold(key: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GATEWAY_VALKEY_URL", "redis://test.invalid")
    cache = AsyncMock()
    monkeypatch.setattr(moderation, "_shared_client", lambda: cache)
    auth = SimpleNamespace(metadata=key, team_metadata={})
    model = "chat-a"
    rules = LensRules(output_tokens=2048, input_chars=8192)
    guard = LensGuard(model=model, version=1, rules=rules)
    cache.hget.return_value = guard.model_dump_json()
    reserve = AsyncMock()
    traces: list[RequestTrace] = []
    # 关闭关键词审核也不得绕过已复核的模型策略。
    hooks = GatewayHooks(
        reserver=reserve, moderation=ModerationGate(enabled=False), trace_publisher=traces.append
    )
    rejects: list[tuple[dict[str, Any], str]] = [
        ({}, "output_limit"),
        ({"max_output_tokens": 3000}, "output_limit"),
        ({"max_completion_tokens": 1500, "n": 2}, "output_limit"),
        ({"max_tokens": 256, "messages": [{"content": "x" * 8193}]}, "input_limit"),
    ]
    for data, reason in rejects:
        with pytest.raises(ProxyException) as exc:
            await hooks.async_pre_call_hook(auth, None, {"model": model, **data}, "completion")
        assert exc.value.type == "lens_guard_" + reason
        assert traces[-1].error_code == exc.value.type
        cache.hget.assert_awaited_with(GUARDS, model)
    cache.hget.return_value = LensGuard(
        model=model, version=2, rules=LensRules(paused=True)
    ).model_dump_json()
    with pytest.raises(ProxyException) as exc:
        await hooks.async_pre_call_hook(auth, None, {"model": model}, "completion")
    assert exc.value.type == "lens_guard_paused"
    reserve.reserve.assert_not_awaited()
    cache.hget.return_value = None
    with pytest.raises(ProxyException):
        await hooks.moderation.check_input(auth, {"model": model})
    await hooks.moderation.check_input(auth, {"model": "other"})
    cache.hget.return_value = LensGuard(model=model, version=3, rules=LensRules()).model_dump_json()
    await hooks.async_pre_call_hook(auth, None, {"model": model}, "completion")
    reserve.reserve.assert_awaited_once()
