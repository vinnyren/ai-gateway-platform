"""网关热路径用的价目快照（方案 5.5、5.6）。

portal_worker 把最新已发布价目表的售价（已折算为人民币）写入 Valkey，LiteLLM 插件据此估算
预扣金额，结算时 worker 再按同一版本号从门户库复算。

    gw:pricebook:<版本>   该版本的快照 JSON，写入后不再修改
    gw:pricebook:current  当前版本号

先写版本内容、再切换 current，读者只要跟着 current 走就一定能读到完整快照。
"""

import json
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


async def current_version(valkey: "redis.Redis") -> int | None:
    raw = await valkey.get(CURRENT_KEY)
    return None if raw is None else int(raw)


async def publish(valkey: "redis.Redis", snapshot: PriceSnapshot) -> None:
    body = json.dumps({"version": snapshot.version, "sell": snapshot.sell}, sort_keys=True)
    await valkey.set(version_key(snapshot.version), body)
    await valkey.set(CURRENT_KEY, str(snapshot.version))


async def load(valkey: "redis.Redis", version: int) -> PriceSnapshot | None:
    raw = await valkey.get(version_key(version))
    if raw is None:
        return None
    data = json.loads(raw)
    return PriceSnapshot(version=int(data["version"]), sell=data["sell"])


async def load_current(valkey: "redis.Redis") -> PriceSnapshot | None:
    version = await current_version(valkey)
    return None if version is None else await load(valkey, version)
