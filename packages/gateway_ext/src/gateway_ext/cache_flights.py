"""同一进程合并同一作用域内的并发重复查询。等待者始终走原生缓存、输出审核和计量。"""

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import litellm
from litellm.caching import caching_handler

from gw_contracts.routing import fingerprint

if TYPE_CHECKING:
    from gateway_ext.http_contract import RequestContext

_WAIT_SECONDS = 2.0
_MAX_LIVE = 2048
_active: dict[str, asyncio.Event] = {}


@dataclass
class Metrics:
    queries: int = 0
    hits: int = 0
    waited: int = 0
    timed_out: int = 0


metrics = Metrics()


def stamp_input(data: dict[str, Any], stash: dict[str, Any]) -> None:
    from gateway_ext.routing import count_tokens

    # 语义命中的 usage 来自旧问题，在受信预扣信息中单独记录本次输入量。
    stash["semantic_tokens"] = count_tokens(str(data.get("model") or ""), messages=data["messages"])


async def join(ctx: "RequestContext", data: dict[str, Any]) -> None:
    """输入审核和授权后调用。用完整问题判断重复，禁止按语义桶合并不同问题。"""
    options = data.get("cache")
    cache = litellm.cache
    if (
        not isinstance(options, dict)
        or options.get("use-cache") is not True
        or not options.get("namespace")
        or not getattr(cache, "type", "").endswith("-semantic")
        or ctx.cache_flight is not None
    ):
        return
    metrics.queries += 1
    scope = options["namespace"]
    key = fingerprint([scope, data["messages"]])
    if event := _active.get(key):
        metrics.waited += 1
        ctx.cache_flight = Flight()
        try:
            async with asyncio.timeout(_WAIT_SECONDS):
                await event.wait()
        except TimeoutError:
            metrics.timed_out += 1
        # 等待期间配置可能已切换。不得把旧命名空间带到新后端。
        ttl = getattr(cache, "ttl", None)
        expired = ttl and str(int(time.time() // ttl)) != scope.split(":")[-2]
        if litellm.cache is not cache or expired:
            data["cache"] = {"no-cache": True, "no-store": True, "use-cache": False}
        return
    ctx.cache_flight = Flight()
    if len(_active) < _MAX_LIVE:
        ctx.cache_flight.key = key
        _active[key] = asyncio.Event()


@dataclass
class Flight:
    key: str = ""

    def finish(self, cached: bool) -> None:
        if cached:
            metrics.hits += 1
        if not self.key:
            return
        # 1.113.3 在后台写入向量。只等待继承本次请求上下文的写任务，不串行化其他用户。
        # 升级后不再公开任务集合时立即唤醒，等待者仍需自行查库。
        from gateway_ext.http_contract import current

        request = current.get()
        pending = [
            task
            for task in tuple(getattr(caching_handler, "_PENDING_CACHE_WRITES", ()))
            if not task.done() and task.get_context().get(current) is request
        ]
        event = _active[self.key]

        def release(*_: object) -> None:
            if _active.get(self.key) is event:
                _active.pop(self.key)
                event.set()

        if pending:
            timer = asyncio.get_running_loop().call_later(_WAIT_SECONDS, release)

            def done(_: object) -> None:
                if all(task.done() for task in pending):
                    timer.cancel()
                    release()

            for task in pending:
                task.add_done_callback(done)
        else:
            release()
