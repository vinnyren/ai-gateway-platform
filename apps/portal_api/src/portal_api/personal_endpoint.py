"""Validate user-configured public endpoints at registration and pin DNS at use."""

import ipaddress
import re
import socket
from urllib.parse import urlsplit

import httpx


def hostname(base: str) -> str:
    # A credential has exactly one immutable origin. No port overrides,
    # credentials, URL escapes, address literals, dot segments or query strings.
    parts = urlsplit(base)
    host = parts.hostname or ""
    if (
        not base.startswith("https://")
        or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?:/[A-Za-z0-9._~-]+)*", base)
        or len(host) > 253
        or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
        or host.endswith((".localhost", ".local", ".internal"))
        or any(segment in (".", "..") for segment in parts.path.split("/"))
        or parts.path.lower().endswith("/chat/completions")
    ):
        raise ValueError("Expected a public HTTPS API base")
    return host


def destination(base: str, suffix: str = "/chat/completions") -> tuple[httpx.URL, str]:
    host = hostname(base)
    records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(info[4][0]) for info in records]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise ValueError("Public DNS addresses required")
    # Connect directly to the validated IP. The original hostname is still
    # required for both the HTTP virtual host and TLS certificate verification.
    ip = min(ips, key=lambda addr: addr.version)
    return httpx.URL(base + suffix).copy_with(host=str(ip)), host
