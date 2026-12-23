"""Apply the same published catalog to authenticated model discovery and billing."""

import json
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.routing import APIRoute

from gateway_ext.publisher import _shared_client
from gw_contracts.billing_state import ACCOUNT_PREFIX
from gw_contracts.events import CUSTOMER_ORG_FIELD
from gw_contracts.publication import CATALOG, PUBLICATION_KEY, Publication


async def published(client: Any) -> dict[str, Publication]:
    # A missing/expired snapshot is different from an empty, successfully published one.
    raw = await client.get(PUBLICATION_KEY)
    if raw is None:
        raise ValueError("上架快照未就绪")
    return CATALOG.validate_json(raw)


async def member_products(client: Any, org: str, member: str) -> set[str] | None:
    # 一次性读取同一代的启用标志和成员范围。映射缺失时不显示产品。
    raw = await client.eval(
        """
        if redis.call('HEXISTS', KEYS[1], 'check_products') == 0 then return 'true' end
        return redis.call('HGET', KEYS[2], ARGV[1]) or '{}'
        """,
        2,
        ACCOUNT_PREFIX + org,
        "gw:cm:products:" + org,
        member,
    )
    allowed = json.loads(raw)
    return None if allowed is True else set(allowed)


def filter_discovery(original: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    @wraps(original)
    async def scoped(**kwargs: Any) -> Any:
        auth = kwargs["user_api_key_dict"]
        meta = getattr(auth, "metadata", None) or {}
        if meta.get("kind") != "customer":
            return await original(**kwargs)
        org = str(meta.get(CUSTOMER_ORG_FIELD) or "")
        if not org:
            raise HTTPException(403, "令牌未绑定客户组织")
        try:
            client = _shared_client()
            releases = await published(client)
            scope = await member_products(client, org, str(meta.get("member_id") or ""))
        except Exception as exc:
            raise HTTPException(503, "模型发布快照暂不可用") from exc

        def visible(name: str) -> bool:
            return (
                (scope is None or name in scope)
                and name in releases
                and releases[name].allows(name, org)
            )

        if "model_id" in kwargs:
            if not visible(kwargs["model_id"]):
                raise HTTPException(404, "模型未上架")
            return await original(**kwargs)
        # Intersect LiteLLM's own team/key permissions. Never return unfiltered metadata.
        result = jsonable_encoder(await original(**kwargs))
        if not isinstance(result, dict) or not isinstance(result.get("data"), list):
            raise HTTPException(503, "网关未返回可核对的模型清单")
        items = [x for x in result["data"] if isinstance(x, dict) and visible(x.get("id", ""))]
        from gateway_ext.chat_alias import aliases

        granted = {x["id"] for x in items}
        items.extend(
            {"id": alias, "object": "model", "owned_by": "gateway"}
            for alias, target in aliases().items()
            if target in granted and alias not in granted
        )
        if "has_more" in result:
            return {
                "data": items,
                "has_more": False,
                "first_id": items[0]["id"] if items else None,
                "last_id": items[-1]["id"] if items else None,
            }
        return {"object": "list", "data": items}

    return scoped


def install(app: Any) -> None:
    """Keep the pinned proxy's own FastAPI authentication and key restrictions intact."""
    paths = {"/models", "/v1/models", "/models/{model_id}", "/v1/models/{model_id}"}
    installed: set[str] = set()
    for route in app.routes:
        if (
            isinstance(route, APIRoute)
            and route.path in paths
            and "GET" in (route.methods or set())
        ):
            if not route.dependant.call or not any(
                d.name == "user_api_key_dict" for d in route.dependant.dependencies
            ):
                raise RuntimeError("模型目录接口鉴权契约已变化")
            route.dependant.call = filter_discovery(route.dependant.call)
            installed.add(route.path)
    if installed != paths:
        raise RuntimeError("未找到完整的 LiteLLM 模型目录接口")
