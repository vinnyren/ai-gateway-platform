"""受控路由替身，禁止真实上游和外部回调。"""

from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import AsyncMock

import pytest
from litellm.proxy._types import ProxyException

from gateway_ext import bundles
from gw_contracts.bundles import BundleConfig


class Router:
    def __init__(self, fail: set[str]) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    def registry(self) -> "Router":
        return self

    def deployments(self, model_name: str) -> list[dict[str, Any]]:
        return [{"model_info": {"id": "test-" + model_name, "gw_model_kind": "large_chat"}}]

    async def acompletion(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        model = kwargs["model"]
        if model in self.fail:
            raise TimeoutError
        return SimpleNamespace(
            _hidden_params={"model_id": "test-" + model},
            usage={"prompt_tokens": 20, "completion_tokens": 3},
            choices=[
                SimpleNamespace(message=SimpleNamespace(content="1" if model == "a" else "答案"))
            ],
        )


def config(mode: Literal["router", "pipeline", "ensemble"]) -> BundleConfig:
    return BundleConfig(
        version="2.0",
        members=["a", "b"],
        channels={x: ["test-" + x] for x in ("a", "b", "doc")},
        combination=mode,
        threshold_bps=-1500,
        rollout=100,
        audience="public",
    )


def request() -> dict[str, Any]:
    return {
        "model": "doc",
        "messages": [{"role": "user", "content": "文本"}],
        "metadata": {"hold": "bad"},
        "headers": {"Authorization": "bad"},
    }


@pytest.mark.parametrize("mode", ["router", "pipeline", "ensemble"])
async def test_bundle_isolated_success_and_degrade(
    mode: Literal["router", "pipeline", "ensemble"],
) -> None:
    for failures in [set(), {"a"}]:
        router = Router(failures)
        req = request()
        gate = AsyncMock()
        bundles.check(config(mode), "doc", "org", req)
        ev = await bundles.execute(config(mode), router, None, req, gate)
        assert len(router.calls) == 2 and gate.check_input.await_count == 3
        assert all("headers" not in c and "metadata" not in c for c in router.calls)
        assert "答案" in req["messages"][-1]["content"]
        assert "答案" not in ev.model_dump_json()
        assert ev.stages[1].usage.total_tokens == 23
        assert ev.sale(10000, True) == (5000 if failures else 10000)
        assert ev.sale(10000, False) == 0


async def test_bundle_rejects_unverified_or_unavailable_members() -> None:
    cfg = config("pipeline")
    with pytest.raises(ProxyException):
        bundles.check(cfg, "doc", "org", request() | {"stream": True})
    with pytest.raises(ProxyException):
        bundles.check(cfg.model_copy(update={"audience": "preview"}), "doc", "org", request())
    router = Router({"a", "b"})
    with pytest.raises(ProxyException):
        await bundles.execute(cfg, router, None, request(), AsyncMock())
    cfg.channels["a"] = ["new"]
    router.calls.clear()
    with pytest.raises(ProxyException):
        await bundles.execute(cfg, router, None, request(), AsyncMock())
    assert not router.calls
