"""令牌来源 IP 白名单（方案 5.17：替代 LiteLLM Enterprise 的 IP 白名单）。纯逻辑，不做 IO。

门户签发、修改令牌时用 normalize_cidrs 校验并规范化；网关插件在 pre-call 用 client_ip 从对端地址与
X-Forwarded-For 推出调用方 IP，再用 allowed 判断。白名单为空表示不限来源。
"""

import ipaddress
from collections.abc import Iterable, Sequence
from functools import lru_cache

MAX_CIDRS = 16

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class CidrError(ValueError):
    """白名单条目不合法（中文消息可直接返回给调用方）。"""


def normalize_cidrs(values: Iterable[str]) -> list[str]:
    """校验并规范化：单个 IP 补成 /32 或 /128，去重并保持原顺序。

    主机位不为零的网段（如 10.0.0.5/8）直接拒绝而不是悄悄改成 10.0.0.0/8：多半是笔误，
    静默放宽会让白名单比本意大得多。
    """
    out: list[str] = []
    for raw in values:
        text = raw.strip()
        if not text:
            raise CidrError("IP 白名单里有空条目")
        try:
            network = ipaddress.ip_network(text, strict=True)
        except ValueError as exc:
            raise CidrError(f"不是合法的 IP 或网段：{text}") from exc
        canonical = str(_unmapped(network))
        if canonical not in out:
            out.append(canonical)
    if len(out) > MAX_CIDRS:
        raise CidrError(f"IP 白名单最多 {MAX_CIDRS} 条")
    return out


def _unmapped(network: IPNetwork) -> IPNetwork:
    """::ffff:a.b.c.d/1xx 写法统一成 IPv4 网段，与 client_ip 的处理一致。"""
    if isinstance(network, ipaddress.IPv6Network):
        mapped = network.network_address.ipv4_mapped
        if mapped is not None and network.prefixlen >= 96:
            return ipaddress.IPv4Network((mapped, network.prefixlen - 96))
    return network


def parse_ip(text: str) -> IPAddress | None:
    """解析单个地址，容忍代理写进来的端口（1.2.3.4:5678、[2001:db8::1]:443）与 IPv4 映射写法。"""
    text = text.strip()
    if text.startswith("[") and "]" in text:
        text = text[1 : text.index("]")]
    elif text.count(":") == 1:  # IPv4 带端口；IPv6 至少两个冒号
        text = text.split(":", 1)[0]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def client_ip(peer: str | None, forwarded_for: str | None, trusted_hops: int) -> IPAddress | None:
    """从右往左数过 trusted_hops 个可信代理，取下一个地址作为调用方 IP。

    链 = X-Forwarded-For 各项＋直连对端。每个可信代理都把它看到的对端追加在最右，所以从右数第
    trusted_hops+1 个是最外层可信代理看到的调用方；它左边的内容调用方可以随便伪造，一律不看。
    链比可信代理数还短（绕过了入口直连网关），或该位置不是合法地址，返回 None：调用方据此拒绝。
    """
    if trusted_hops < 0:
        raise ValueError("trusted_hops 不能为负")
    chain = [part for part in (forwarded_for or "").split(",") if part.strip()]
    if peer:
        chain.append(peer)
    if len(chain) <= trusted_hops:
        return None
    return parse_ip(chain[-(trusted_hops + 1)])


@lru_cache(maxsize=4096)
def _network(cidr: str) -> IPNetwork:
    return ipaddress.ip_network(cidr, strict=False)


def allowed(ip: IPAddress, cidrs: Sequence[str]) -> bool:
    """ip 落在任一网段内即放行。网段写错（不该发生：签发时已校验）按不匹配处理。"""
    for cidr in cidrs:
        try:
            if ip in _network(cidr):
                return True
        except ValueError:
            continue
    return False
