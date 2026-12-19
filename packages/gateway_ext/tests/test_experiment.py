"""内部实验模型的运行时硬过滤（ADR-0018 第 3 道）。"""

from types import SimpleNamespace
from typing import Any

import pytest
from litellm.proxy._types import ProxyException

from gateway_ext import experiment
from gateway_ext.billing import Reserver
from gateway_ext.hooks import GatewayHooks
from gw_contracts.events import CUSTOMER_ORG_FIELD

CUSTOMER_KEY = {"kind": "customer", "token_id": "t", CUSTOMER_ORG_FIELD: "org-1"}
INTERNAL_KEY = {"kind": "internal", "token_id": "t", "department_id": "dep-1"}


def _key(meta: dict[str, Any] | None, team: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(metadata=meta, team_metadata=team)


@pytest.mark.parametrize(
    ("key", "data"),
    [
        (_key(CUSTOMER_KEY), {"model": "exp/claude"}),
        # key 上没有标记，但 team 是客户组织
        (_key({}, {"kind": "customer", CUSTOMER_ORG_FIELD: "org-1"}), {"model": "exp/claude"}),
        (_key({CUSTOMER_ORG_FIELD: "org-1"}), {"model": "exp/claude"}),
        # 客户端自带的 fallbacks 也可能把请求带到实验模型
        (_key(CUSTOMER_KEY), {"model": "deepseek-chat", "fallbacks": ["exp/claude"]}),
        (
            _key(CUSTOMER_KEY),
            {"model": "deepseek-chat", "fallbacks": [{"deepseek-chat": ["exp/x"]}]},
        ),
    ],
)
def test_customer_requests_for_experiment_models_are_rejected(
    key: Any, data: dict[str, Any]
) -> None:
    with pytest.raises(ProxyException) as info:
        experiment.check(key, data)
    assert str(info.value.code) == "403"
    assert info.value.type == "model_not_allowed"


@pytest.mark.parametrize(
    ("key", "data"),
    [
        (_key(CUSTOMER_KEY), {"model": "deepseek-chat"}),
        (_key(INTERNAL_KEY), {"model": "exp/claude"}),
        (_key(None), {"model": "exp/claude"}),  # master key 等非门户 key
    ],
)
def test_other_requests_pass(key: Any, data: dict[str, Any]) -> None:
    experiment.check(key, data)


class _CountingReserver(Reserver):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def reserve(
        self, user_api_key_dict: Any, data: dict[str, Any], *, input_only: bool = False
    ) -> None:
        self.calls += 1


async def test_pre_call_rejects_before_moderation_and_reservation() -> None:
    reserver = _CountingReserver()
    hooks = GatewayHooks(reserver=reserver)
    with pytest.raises(ProxyException):
        await hooks.async_pre_call_hook(
            _key(CUSTOMER_KEY, {"kind": "customer"}), None, {"model": "exp/claude"}, "completion"
        )
    assert reserver.calls == 0
