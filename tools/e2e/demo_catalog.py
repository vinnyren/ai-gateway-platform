"""隔离验收专用。用产品接口建立向量渠道、额度池、试跑和回读凭证。"""

import secrets
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from fastapi import FastAPI

from portal_api.price_book import latest

Api = Callable[..., Awaitable[Any]]


async def ready_vector(app: FastAPI, api: Api, model: str = "index-vector") -> None:
    if app.state.settings.env != "e2e" or not isinstance(
        getattr(app.state, "model_trial_transport", None), httpx.MockTransport
    ):
        raise RuntimeError("需要本地模拟上游")
    rows = await api("/channels", method="GET")
    channel = next((r for r in rows if r["model"] == model), None)
    if channel is None:
        async with app.state.sessionmaker() as session:
            row = await latest(session)
            assert row
            content: dict[str, Any] = dict(row.content)
        content["models"][model] = {
            "base_cost": {"currency": "CNY", "input": 1000000, "output": 0},
            "ratio_ppm": 1000000,
        }
        approval = await api(
            "/price-books/publish-requests", "ops", {"content": content, "reason": "上架测试"}
        )
        await api("/approvals/" + approval["id"] + "/approve", "finance", {})
        channel = await api(
            "/channels",
            "admin",
            dict(
                name="demo-" + model,
                model=model,
                compliance_level="official",
                provider="openai_compatible",
                model_kind="embedding",
                rpm=90,
                tpm=120000,
                timeout_seconds=30,
                max_retries=1,
                context_tokens=8192,
                dimensions=1024,
                upstream_model=model,
                base_url="https://demo.invalid/v1",
                weight=1,
                priority=1,
            ),
        )
    base = "/model-releases"
    key = channel["id"]
    connection = await api(
        base + "/connections",
        "admin",
        dict(name="检索-" + model, channel_id=key, secret=secrets.token_hex(20)),
    )
    pool = await api(
        base + "/pools",
        "admin",
        dict(name="配额-" + model, connection_id=connection["id"], rpm=500, tpm=500000),
    )
    await api(
        base + "/bindings",
        "admin",
        dict(
            channel_id=key,
            pool_id=pool["id"],
            contract="向量-" + model,
            unit="tokens",
            rpm=90,
            tpm=120000,
        ),
    )
    board = await api(base, method="GET")
    binding = next(b for b in board["bindings"] if b["channel_id"] == key)
    result = await api(
        base + "/bindings/" + key + "/trial",
        "admin",
        dict(revision=binding["revision"], candidate=model),
    )
    if not result["ok"]:
        raise RuntimeError("本地向量模型试跑失败")


def mount_catalog_fixture(app: FastAPI, headers: Callable[[str, str], dict[str, str]]) -> None:
    @app.post("/e2e/staff/catalog", include_in_schema=False)
    async def ready() -> dict[str, str]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://e2e"
        ) as client:

            async def api(
                path: str, user: str = "admin", data: Any = None, method: str = "POST"
            ) -> Any:
                response = await client.request(
                    method, "/api/v1" + path, json=data, headers=headers("staff", user)
                )
                if not response.is_success:
                    raise RuntimeError(f"{path}: {response.status_code} {response.text[:140]}")
                return response.json() if response.content else None

            model = "qa-vec-" + secrets.token_hex(3)
            await ready_vector(app, api, model)
            return {"model": model}
