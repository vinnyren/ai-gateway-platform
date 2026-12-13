"""Valkey 连接：单实例或 Sentinel 托管的主从，统一用一个 URL 表达（方案 11.2）。

LiteLLM 插件、portal-worker 等所有客户端都经 :func:`connect` 建连，部署只需改 URL：

- ``redis://[:口令@]主机:端口/库``、``rediss://...``：单实例，原样交给 redis-py
- ``redis+sentinel://[:口令@]哨兵1:端口,哨兵2:端口,.../主库名/库``：经 Sentinel 发现当前主库
  （哨兵地址用主机名或 IPv4；多主机地址里放不了 IPv6 字面量）。
  查询参数 ``sentinel_password`` 为哨兵自身的口令（哨兵未设口令时省略）；``ssl=true`` 走 TLS

故障切换时，旧主库降为从库后的写入会报 READONLY，redis-py 的 Sentinel 连接把它转成连接错误并
断开；客户端配置了重试，会重新向 Sentinel 查询主库后重发，调用方感知到的只是一次稍慢的请求。

redis-py 8.2 的命令重试在重连时直接调用 ``connect_check_health``，绕过了 Sentinel 连接的
``connect()``，于是旧主库宕机后每次重试都连回旧地址、直到重试耗尽（本地实测卡 15 s 后失败）。
:class:`_FailoverConnection` 让未连接时的发送一律走 ``connect()``，每次重连都重新问 Sentinel。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import redis.asyncio as redis
from redis.asyncio.retry import Retry
from redis.asyncio.sentinel import (
    Sentinel,
    SentinelManagedConnection,
    SentinelManagedSSLConnection,
)
from redis.backoff import ExponentialBackoff
from redis.exceptions import BusyLoadingError, ReadOnlyError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

SENTINEL_SCHEME = "redis+sentinel"

# Sentinel 默认 down-after 5 s、选主与切换通常再要数秒；重试总时长要覆盖这段时间
RETRIES = 10
BACKOFF_BASE_S = 0.1
BACKOFF_CAP_S = 2.0


@dataclass(frozen=True)
class SentinelTarget:
    nodes: list[tuple[str, int]]
    master: str
    db: int = 0
    password: str | None = None
    sentinel_password: str | None = None
    ssl: bool = False


def parse_sentinel_url(url: str) -> SentinelTarget:
    """解析 ``redis+sentinel://[:口令@]h1:p1,h2:p2/主库名[/库][?sentinel_password=...]``。"""
    parts = urlsplit(url)
    if parts.scheme != SENTINEL_SCHEME:
        raise ValueError(f"不是 {SENTINEL_SCHEME}:// 地址")
    userinfo, _, hosts = parts.netloc.rpartition("@")
    password = unquote(userinfo.partition(":")[2]) if userinfo else None
    nodes = []
    for item in hosts.split(","):
        host, sep, port = item.strip().rpartition(":")
        if not sep or not host:
            raise ValueError(f"哨兵地址须为 主机:端口，得到 {item!r}")
        nodes.append((host, int(port)))
    path = [p for p in parts.path.split("/") if p]
    if not path:
        raise ValueError("缺少主库名：redis+sentinel://哨兵.../<主库名>/<库>")
    if len(path) > 2:
        raise ValueError(f"路径只能是 /<主库名>[/<库>]，得到 {parts.path!r}")
    query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
    sentinel_password = query.pop("sentinel_password", None)
    ssl = query.pop("ssl", "false").lower() in ("1", "true", "yes")
    if query:
        raise ValueError(f"不支持的参数：{sorted(query)}")
    return SentinelTarget(
        nodes=nodes,
        master=unquote(path[0]),
        db=int(path[1]) if len(path) == 2 else 0,
        password=password or None,
        sentinel_password=sentinel_password or None,
        ssl=ssl,
    )


def _retry() -> Retry:
    return Retry(ExponentialBackoff(cap=BACKOFF_CAP_S, base=BACKOFF_BASE_S), RETRIES)


# 主从切换中会出现的错误：都可以安全地重新发现主库后重发
RETRY_ON = [RedisConnectionError, RedisTimeoutError, ReadOnlyError, BusyLoadingError]


class _FailoverConnection(SentinelManagedConnection):
    async def send_packed_command(
        self, command: bytes | str | Iterable[bytes], check_health: bool = True
    ) -> None:
        if not self.is_connected:
            await self.connect()  # type: ignore[no-untyped-call]  # 经 Sentinel 重新发现主库
        await super().send_packed_command(command, check_health)


class _FailoverSSLConnection(_FailoverConnection, SentinelManagedSSLConnection):
    pass


def connect(url: str, **kwargs: Any) -> redis.Redis:
    """按 URL 建立 Valkey 客户端（单实例或 Sentinel 主库），带切换重试。"""
    options: dict[str, Any] = {
        "retry": _retry(),
        "retry_on_error": RETRY_ON,
        "health_check_interval": 30,
        # 主库所在 Pod 消失时连接收不到 RST，没有读超时会一直挂住；阻塞命令须短于此值
        "socket_timeout": 10,
        "socket_connect_timeout": 5,
        **kwargs,
    }
    if not url.startswith(f"{SENTINEL_SCHEME}://"):
        return redis.from_url(url, **options)
    target = parse_sentinel_url(url)
    # 哨兵查询要快失败：一个哨兵不可达就换下一个
    sentinel_kwargs: dict[str, object] = {
        "ssl": target.ssl,
        "socket_timeout": 1,
        "socket_connect_timeout": 1,
    }
    if target.sentinel_password:
        sentinel_kwargs["password"] = target.sentinel_password
    sentinel = Sentinel(
        target.nodes,
        sentinel_kwargs=sentinel_kwargs,
    )
    return sentinel.master_for(  # type: ignore[no-any-return]
        target.master,
        db=target.db,
        password=target.password,
        connection_class=_FailoverSSLConnection if target.ssl else _FailoverConnection,
        **options,
    )
