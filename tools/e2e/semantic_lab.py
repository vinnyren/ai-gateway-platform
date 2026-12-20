"""用真实 Qdrant 和本机句向量核对 LiteLLM 语义查询。只创建、清理当次生成的集合。"""

import asyncio
import json
import os
import sys
import uuid
from types import SimpleNamespace
from typing import Any

import httpx


def loopback(event: str, args: tuple[Any, ...]) -> None:
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] != "127.0.0.1":
        raise PermissionError("联调仅允许回环连接")


async def main() -> None:
    sys.addaudithook(loopback)
    url = f"http://127.0.0.1:{int(os.environ['E2E_VECTOR_PORT'])}"
    qdrant = f"http://127.0.0.1:{int(os.environ['E2E_QDRANT_PORT'])}"
    base = url + "/v1"
    os.environ.update(
        OPENAI_API_BASE=base,
        OPENAI_BASE_URL=base,
        OPENAI_API_KEY="local-only",
        QDRANT_URL=qdrant,
        QDRANT_API_KEY="",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        NO_PROXY="*",
        no_proxy="*",
    )
    import litellm
    from fastapi import FastAPI
    from litellm.caching import caching_handler
    from litellm.caching.caching import Cache

    from gateway_ext import cache_flights, routing
    from gateway_ext.billing import BILLING_FIELD
    from gateway_ext.http_contract import InferenceContract, current
    from gateway_ext.routing_policy import enforce
    from gateway_ext.trace import Trace
    from gateway_ext.usage import build_usage_event
    from gw_domain.pricing import PriceRule, TokenPrices, Usage, compute_amount
    from portal_api.routing_policy import RoutingPolicy

    store = "lab-" + uuid.uuid4().hex
    backend = "qdrant-semantic"
    profiles = {backend: {"store": store, "model": "openai/zh-hans", "dimensions": 640}}
    os.environ["GATEWAY_CACHE_PROFILES"] = json.dumps(profiles)
    os.environ["GATEWAY_SEMANTIC_CACHE_TENANTS"] = "customer_org:alpha,customer_org:beta"
    policy = RoutingPolicy.model_validate(
        {"cache": backend, "cache_plan": backend, "similarity": 95, "cache_ttl": 86400}
    )
    litellm.api_base = base
    client = httpx.AsyncClient(trust_env=False, timeout=30)

    async def counts() -> dict[str, int]:
        return dict((await client.get(url + "/counts")).json())

    def request(
        text: str, org: str = "alpha", token: str = "key", user: str = "one"
    ) -> dict[str, Any]:
        auth = SimpleNamespace(
            metadata={"kind": "customer", "gw_customer_org_id": org, "token_id": token}
        )
        data: dict[str, Any] = {
            "model": "openai/lab",
            "user": user,
            "messages": [{"role": "user", "content": text}],
            "cache": {"use-cache": True, "namespace": "untrusted"},
            "metadata": {
                "redis_namespace": "untrusted",
                "user_api_key_auth_metadata": auth.metadata,
            },
        }
        enforce(auth, data, "acompletion")
        return data

    async def ask(data: dict[str, Any]) -> Any:
        return await litellm.acompletion(
            **data,
            api_base=base,
            api_key="local-only",
            num_retries=0,
            timeout=8,
        )

    app = FastAPI()
    app.add_middleware(InferenceContract)

    @app.post("/v1/chat/completions")
    async def completion() -> dict[str, Any]:
        context = current.get()
        assert context
        data = request("如何打印电子发票", token="concurrent")
        await cache_flights.join(context, data)
        response = await ask(data)
        context.cached = Trace.cached(data, response)
        return {"id": response.id}

    collection = f"{qdrant}/collections/{store}"
    try:
        cache = Cache(**policy.cache_settings(1, profiles))
        litellm.cache = cache
        prompt, similar, distinct = "如何重置密码", "请问如何重置密码", "怎么开具发票"
        start = await counts()
        first = await ask(request(prompt))
        print("first", first.id, await counts())
        async with asyncio.timeout(12):
            await asyncio.gather(*tuple(getattr(caching_handler, "_PENDING_CACHE_WRITES", ())))
            assert (await client.get(collection)).json()["result"]["points_count"] == 1
        for params, expected in [
            ((similar,), True),
            ((distinct,), False),
            ((prompt, "beta"), False),
            ((prompt, "alpha", "second"), False),
            ((prompt, "alpha", "key", "two"), False),
        ]:
            query = request(*params)
            hit = await cache.async_get_cache(**query)
            print("lookup", params, bool(hit), query["metadata"].get("semantic-similarity"))
            assert bool(hit) is expected
        second = await ask(request(similar))
        print("second", second.id, await counts(), second._hidden_params.get("cache_hit"))
        assert second.id == first.id
        assert (await counts())["generations"] == start["generations"] + 1
        unapproved = request(prompt, "unapproved")
        before = await counts()
        assert not cache.should_use_cache(**unapproved)
        assert not await cache.async_get_cache(**unapproved) and before == await counts()
        # 真实响应命中标记和用量转换到网关标准日志，再走正式计价函数。
        query = request(similar)
        stash: dict[str, Any] = {}
        cache_flights.stamp_input(query, stash)
        event = build_usage_event(
            {
                "litellm_params": {"metadata": {BILLING_FIELD: stash}},
                "standard_logging_object": {
                    "id": second.id,
                    "model": second.model,
                    "metadata": {
                        "user_api_key_auth_metadata": request(similar)["metadata"][
                            "user_api_key_auth_metadata"
                        ],
                        "usage_object": second.usage.model_dump(),
                    },
                    "status": "success",
                    "call_type": "acompletion",
                    "cache_hit": Trace.cached({}, second),
                },
            }
        )
        assert event and event.usage.cache_read_tokens > 0 and event.usage.output_tokens == 0
        assert event.usage.cache_read_tokens == routing.count_tokens(
            query["model"], messages=query["messages"]
        )
        rule = PriceRule(
            TokenPrices(input=10_000_000, output=20_000_000, cache_read=1_000_000), per_request=5
        )
        charge = compute_amount(rule, Usage(**event.usage.model_dump()))
        assert charge == event.usage.cache_read_tokens + 5 and event.response_cost == 0
        print("billing", charge, event.usage.model_dump())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://lab.test"
        ) as gateway:
            replies = await asyncio.gather(
                *(gateway.post("/v1/chat/completions") for _ in range(4))
            )
        headers = [r.headers["x-shuheng-cache"] for r in replies]
        print("concurrent", headers, cache_flights.metrics, await counts())
        assert len({r.json()["id"] for r in replies}) == 1 and headers.count("hit") == 3
        assert (await counts())["generations"] == before["generations"] + 1
        assert cache_flights.metrics.waited == cache_flights.metrics.hits == 3
        print("passed")
    finally:
        await client.delete(collection)
        await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
