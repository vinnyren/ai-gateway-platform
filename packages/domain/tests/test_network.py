import ipaddress

import pytest

from gw_domain.network import (
    MAX_CIDRS,
    CidrError,
    allowed,
    client_ip,
    normalize_cidrs,
    parse_ip,
)


def test_normalize_fills_prefix_dedupes_and_keeps_order() -> None:
    assert normalize_cidrs([" 203.0.113.7 ", "10.0.0.0/8", "203.0.113.7/32", "2001:db8::/32"]) == [
        "203.0.113.7/32",
        "10.0.0.0/8",
        "2001:db8::/32",
    ]


def test_normalize_maps_ipv4_mapped_ipv6_to_ipv4() -> None:
    assert normalize_cidrs(["::ffff:192.0.2.0/120"]) == ["192.0.2.0/24"]


@pytest.mark.parametrize("bad", ["", "  ", "10.0.0.5/8", "300.1.1.1", "example.com", "10.0.0.0/33"])
def test_normalize_rejects_bad_entries(bad: str) -> None:
    with pytest.raises(CidrError):
        normalize_cidrs([bad])


def test_normalize_caps_entries() -> None:
    normalize_cidrs([f"10.0.{i}.0/24" for i in range(MAX_CIDRS)])
    with pytest.raises(CidrError, match="最多"):
        normalize_cidrs([f"10.0.{i}.0/24" for i in range(MAX_CIDRS + 1)])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("203.0.113.7:5678", "203.0.113.7"),
        ("[2001:db8::1]:443", "2001:db8::1"),
        ("2001:db8::1", "2001:db8::1"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("unknown", None),
    ],
)
def test_parse_ip(text: str, expected: str | None) -> None:
    result = parse_ip(text)
    assert (str(result) if result else None) == expected


def test_client_ip_without_proxy_is_the_peer_and_ignores_forged_header() -> None:
    assert str(client_ip("198.51.100.9", "203.0.113.7", 0)) == "198.51.100.9"


def test_client_ip_counts_trusted_hops_from_the_right() -> None:
    # 调用方伪造了最左一项；入口追加了它看到的真实对端 198.51.100.9；网关的对端是入口 10.0.0.2
    xff = "203.0.113.7, 198.51.100.9"
    assert str(client_ip("10.0.0.2", xff, 1)) == "198.51.100.9"
    # 前面再有一层云负载均衡（也追加）
    assert str(client_ip("10.0.0.2", "203.0.113.7, 198.51.100.9, 10.1.0.5", 2)) == "198.51.100.9"


def test_client_ip_fails_closed_when_chain_shorter_than_trusted_hops() -> None:
    # 绕过入口直连网关：没有 X-Forwarded-For，链里只有对端自己
    assert client_ip("198.51.100.9", None, 1) is None
    assert client_ip(None, None, 0) is None


def test_allowed_matches_any_network_and_never_crosses_versions() -> None:
    ip = ipaddress.ip_address("203.0.113.7")
    assert allowed(ip, ["10.0.0.0/8", "203.0.113.0/24"])
    assert not allowed(ip, ["10.0.0.0/8"])
    assert not allowed(ip, ["::/0"])  # IPv6 全网段不放行 IPv4
    assert allowed(ipaddress.ip_address("2001:db8::5"), ["2001:db8::/32"])
    assert not allowed(ip, ["not-a-cidr"])
