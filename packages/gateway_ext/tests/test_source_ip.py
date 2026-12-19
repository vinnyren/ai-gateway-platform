"""令牌来源 IP 白名单的运行时校验（方案 5.17）。"""

from types import SimpleNamespace
from typing import Any

import pytest
from litellm.proxy._types import ProxyException

from gateway_ext import source_ip
from gateway_ext.billing import Reserver
from gateway_ext.hooks import GatewayHooks
from gw_contracts.events import ALLOWED_CIDRS_FIELD


def _key(cidrs: list[str] | None) -> Any:
    meta: dict[str, Any] = {"kind": "customer", "token_id": "t"}
    if cidrs is not None:
        meta[ALLOWED_CIDRS_FIELD] = cidrs
    return SimpleNamespace(metadata=meta, team_metadata={})


def _data(peer: str | None, xff: str | None = None, field: str = "metadata") -> dict[str, Any]:
    headers = {"content-type": "application/json"}
    if xff is not None:
        headers["x-forwarded-for"] = xff
    data: dict[str, Any] = {"model": "m", "proxy_server_request": {"headers": headers}}
    data[field] = {"requester_ip_address": peer} if peer else {}
    return data


def _rejected(key: Any, data: dict[str, Any], hops: int) -> None:
    with pytest.raises(ProxyException) as info:
        source_ip.check(key, data, hops)
    assert (str(info.value.code), info.value.type) == ("403", "ip_not_allowed")


@pytest.mark.parametrize("cidrs", [None, []])
def test_tokens_without_whitelist_are_unrestricted(cidrs: list[str] | None) -> None:
    source_ip.check(_key(cidrs), _data(None), 1)  # 连对端都没有也不管


def test_master_key_without_metadata_passes() -> None:
    source_ip.check(SimpleNamespace(metadata=None), _data("198.51.100.9"), 0)


def test_direct_peer_without_proxies() -> None:
    key = _key(["198.51.100.0/24"])
    source_ip.check(key, _data("198.51.100.9"), 0)
    _rejected(key, _data("203.0.113.7"), 0)
    # 没有可信代理时，调用方自带的 X-Forwarded-For 不算数
    _rejected(key, _data("203.0.113.7", xff="198.51.100.9"), 0)


def test_behind_ingress_uses_rightmost_forwarded_entry() -> None:
    key = _key(["198.51.100.0/24"])
    # 入口（对端 10.0.0.2）追加了它看到的调用方 198.51.100.9；最左一项是调用方伪造的
    source_ip.check(key, _data("10.0.0.2", xff="203.0.113.7, 198.51.100.9"), 1)
    _rejected(key, _data("10.0.0.2", xff="198.51.100.9, 203.0.113.7"), 1)


def test_bypassing_the_ingress_is_rejected() -> None:
    # 配置了 1 层可信代理，请求却直接打到网关：没有 X-Forwarded-For，推不出调用方
    _rejected(_key(["198.51.100.0/24"]), _data("198.51.100.9"), 1)


def test_ipv6_and_header_case() -> None:
    key = _key(["2001:db8::/32"])
    data = _data("10.0.0.2")
    data["proxy_server_request"]["headers"] = {"X-Forwarded-For": "2001:db8::5"}
    source_ip.check(key, data, 1)


def test_conflicting_peer_in_the_other_metadata_dict_is_rejected() -> None:
    # 助手类路由由 LiteLLM 写 litellm_metadata；请求体另带 metadata.requester_ip_address 想冒充
    data = _data("203.0.113.7", field="litellm_metadata")
    data["metadata"] = {"requester_ip_address": "198.51.100.9"}
    _rejected(_key(["198.51.100.0/24"]), data, 0)
    data["metadata"] = {"requester_ip_address": "203.0.113.7"}  # 一致则照常判断
    source_ip.check(_key(["203.0.113.0/24"]), data, 0)


def test_trusted_hops_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GATEWAY_TRUSTED_PROXY_HOPS", "1")
    source_ip.check(_key(["198.51.100.0/24"]), _data("10.0.0.2", xff="198.51.100.9"))
    monkeypatch.setenv("GATEWAY_TRUSTED_PROXY_HOPS", "-1")
    with pytest.raises(ValueError):
        source_ip.trusted_hops()


class _CountingReserver(Reserver):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def reserve(
        self, user_api_key_dict: Any, data: dict[str, Any], *, input_only: bool = False
    ) -> None:
        self.calls += 1


async def test_pre_call_rejects_before_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GATEWAY_TRUSTED_PROXY_HOPS", "0")
    reserver = _CountingReserver()
    hooks = GatewayHooks(reserver=reserver)
    with pytest.raises(ProxyException):
        await hooks.async_pre_call_hook(
            _key(["198.51.100.0/24"]), None, _data("203.0.113.7"), "completion"
        )
    assert reserver.calls == 0


def test_access_deny_region_overnight_and_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime

    monkeypatch.setenv("GATEWAY_TRUSTED_PROXY_HOPS", "0")
    monkeypatch.setenv("GATEWAY_REGION_CIDRS", '{"CN":["192.0.2.0/24"],"SG":["198.51.100.0/24"]}')
    key = _key([])
    key.metadata["portal_policy"] = {
        "access": {
            "denied_cidrs": ["192.0.2.1"],
            "regions": ["CN"],
            "endpoints": ["chat"],
            "start": "22:00",
            "end": "06:00",
        }
    }

    def invoke(ip: str, hour: str, endpoint: str = "acompletion") -> None:
        now = datetime.fromisoformat("2026-12-19T" + hour + ":00+08:00")
        data = _data(ip)
        data["metadata"]["region"] = "CN"
        source_ip.access(key, data, endpoint, now=now)

    invoke("192.0.2.2", "22:00")
    invoke("192.0.2.2", "05:59")
    for addr, at, call, reason in (
        ("192.0.2.2", "06:00", "completion", "outside_access_hours"),
        ("192.0.2.1", "23:00", "completion", "ip_not_allowed"),
        ("198.51.100.9", "00:00", "completion", "region_not_allowed"),
        ("192.0.2.2", "23:30", "embedding", "endpoint_not_allowed"),
    ):
        with pytest.raises(ProxyException) as block:
            invoke(addr, at, call)
        assert block.value.type == reason
    monkeypatch.delenv("GATEWAY_REGION_CIDRS")
    with pytest.raises(ProxyException):
        invoke("192.0.2.2", "22:00")
