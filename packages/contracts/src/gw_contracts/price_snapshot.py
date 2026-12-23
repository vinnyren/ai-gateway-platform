"""网关热路径用的价目快照（方案 5.5、5.6）。

portal_worker 把最新已发布价目表的售价（已折算为人民币）写入 Valkey，LiteLLM 插件据此估算
预扣金额，结算时 worker 再按同一版本号从门户库复算。

    gw:pricebook:<版本>   该版本的快照 JSON，写入后不再修改
    gw:pricebook:current  当前版本号

先写版本内容、再切换 current，读者只要跟着 current 走就一定能读到完整快照。
"""

import json
import time
from dataclasses import dataclass
from typing import Any

import redis.asyncio as redis

CURRENT_KEY = "gw:pricebook:current"


def version_key(version: int) -> str:
    return f"gw:pricebook:{version}"


@dataclass(frozen=True, slots=True)
class PriceSnapshot:
    version: int
    # {"tiers": {等级: {模型: 规则}}, "exclusive": {客户组织 id: {模型: 规则}}}
    sell: dict[str, Any]
    window: dict[str, Any] | None = None

    def effective(self, org: str | None = None, at_ms: int | None = None) -> "PriceSnapshot":
        w = self.window
        if not w:
            return self
        now = at_ms if at_ms is not None else time.time_ns() // 1_000_000
        if (
            now < w["starts"]
            or (w["ends"] is not None and now >= w["ends"])
            or (w["orgs"] and org not in w["orgs"])
        ):
            return PriceSnapshot(version=w["base"], sell=w["sell"])
        return self


async def current_version(valkey: "redis.Redis") -> int | None:
    raw = await valkey.get(CURRENT_KEY)
    return None if raw is None else int(raw)


async def publish(valkey: "redis.Redis", snapshot: PriceSnapshot) -> None:
    body = json.dumps(
        {"version": snapshot.version, "sell": snapshot.sell, "window": snapshot.window},
        sort_keys=True,
    )
    await valkey.set(version_key(snapshot.version), body)
    # 回退同样发布新版本。多个同步进程乱序完成时，迟到的旧版本不能覆盖新版本。
    await valkey.eval(
        """
        local active = redis.call('GET', KEYS[1])
        if active and tonumber(active) > tonumber(ARGV[1]) then return 0 end
        redis.call('SET', KEYS[1], ARGV[1])
        return 1
        """,
        1,
        CURRENT_KEY,
        str(snapshot.version),
    )


async def load(valkey: "redis.Redis", version: int) -> PriceSnapshot | None:
    raw = await valkey.get(version_key(version))
    if raw is None:
        return None
    data = json.loads(raw)
    return PriceSnapshot(version=int(data["version"]), sell=data["sell"], window=data.get("window"))


async def load_current(valkey: "redis.Redis") -> PriceSnapshot | None:
    version = await current_version(valkey)
    snapshot = None if version is None else await load(valkey, version)
    return snapshot.effective() if snapshot else None
