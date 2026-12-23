"""独立 HTTP 客户端检查批次权限、连接中断、状态脱敏和逐项授权。"""

import json
import os
from typing import Any

import httpx
import pytest
import redis.asyncio as redis
from fastapi import FastAPI, Request
from starlette.responses import JSONResponse

from gateway_ext.batches import endpoints
from gateway_ext.http_contract import InferenceContract


async def test_gateway_batch_isolation_and_auth_per_item() -> None:
    url = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not url:
        pytest.skip("需要独立 Valkey")
    cache = redis.from_url(url)
    app = FastAPI()
    app.add_middleware(InferenceContract)
    app.include_router(endpoints(cache))
    seen = []
    keys = []

    @app.get("/v1/models")
    async def models(req: Request) -> JSONResponse:
        return JSONResponse(
            {}, status_code=401 if req.headers["authorization"] == "Bearer sk-invalid" else 200
        )

    @app.post("/v1/chat/completions")
    async def chat(req: Request) -> JSONResponse:
        assert req.headers["authorization"] == "Bearer sk-valid"
        assert req.headers["x-forwarded-for"] == "192.0.2.5"
        keys.append(req.headers["idempotency-key"])
        seen.append((await req.json())["messages"][0]["content"])
        if len(seen) > 1:
            return JSONResponse({"error": "internal text"}, 403)
        return JSONResponse(
            {"choices": [{"message": {"content": "private-output"}}], "usage": {"total_tokens": 3}}
        )

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client:
            path = "/v1/shuheng/batches"
            query = path + "?model=m&max_tokens=12"
            headers = {
                "authorization": "Bearer sk-valid",
                "x-forwarded-for": "192.0.2.5",
                "content-type": "text/plain",
            }
            assert (await client.post(query, content="x")).status_code == 401
            assert (
                await client.post(
                    query, content="x", headers=headers | {"authorization": "Bearer sk-invalid"}
                )
            ).status_code == 403
            assert (await client.post(query, content="\n", headers=headers)).status_code == 422
            assert (
                await client.post(query, content="x" * (256 * 1024 + 1), headers=headers)
            ).status_code == 413
            accepted = await client.post(
                query, content="private-one\nprivate-two\nprivate-three", headers=headers
            )
            assert accepted.status_code == 202
            assert seen == ["private-one", "private-two"] and len(set(keys)) == 2
            packets: list[dict[str, Any]] = [
                json.loads(line) for line in accepted.text.splitlines()
            ]
            assert packets[1]["output"] == "private-output"
            assert packets[-1]["batch"]["state"] == "interrupted"
            url = path + "/" + packets[0]["batch"]["id"]
            result = await client.get(url, headers=headers)
            assert result.status_code == 200
            assert result.json()["items"][0]["tokens"] == 3
            assert len(result.json()["items"][1]["request_id"]) == 32
            assert result.json()["items"][1]["status"] == 403
            for private in ("private", "sk-valid", "internal text"):
                assert private not in result.text
            other = headers | {"authorization": "Bearer sk-other"}
            assert (await client.get(url, headers=other)).status_code == 404
            assert (await client.post(url + "/cancel", headers=other)).status_code == 404
    finally:
        await cache.aclose()


async def test_background_upload_run_once_and_retrieve_after_disconnect() -> None:
    import asyncio
    from hashlib import sha256

    url = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not url:
        pytest.skip("需要独立 Valkey")
    cache = redis.from_url(url)
    app = FastAPI()
    app.include_router(endpoints(cache))
    seen = []
    first = asyncio.Event()
    release = asyncio.Event()

    @app.get("/v1/models")
    async def models() -> dict[str, str]:
        return {}

    @app.post("/v1/chat/completions")
    async def chat(req: Request) -> JSONResponse:
        seen.append((await req.json())["messages"][0]["content"])
        first.set()
        await release.wait()
        return JSONResponse(
            {"choices": [{"message": {"content": "private-result"}}], "usage": {"total_tokens": 7}}
        )

    base = "/v1/shuheng/batches"
    headers = {"authorization": "Bearer sk-one", "content-type": "text/plain"}
    other = {"authorization": "Bearer sk-other"}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client:
            file = (
                await client.post(
                    base + "/files", content="private-one\nprivate-two", headers=headers
                )
            ).json()
            uid = file["id"]
            url = base + "/" + uid
            key = "gw:batch:" + sha256((uid.replace("-", "") + "sk-one").encode()).hexdigest()
            sealed = await cache.get(key + ":input")
            assert isinstance(sealed, bytes) and b"private" not in sealed
            submit = base + "/files/" + uid + "/submit?model=chat&max_tokens=20"
            assert (await client.post(submit, headers=other)).status_code == 404
            responses = await asyncio.gather(
                *(client.post(submit, headers=headers) for _ in range(2))
            )
            assert all(r.json()["id"] == uid for r in responses)
            await asyncio.wait_for(first.wait(), 3)
            assert not await cache.exists(key + ":input")
            assert (await client.get(url, headers=headers)).json()["state"] == "running"
            assert (await client.post(url + "/cancel", headers=headers)).is_success
        release.set()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client:
            for _ in range(100):
                status = await client.get(url, headers=headers)
                if status.json()["state"] != "running":
                    break
                await asyncio.sleep(0.02)
            assert status.json()["state"] == "cancelled" and "private" not in status.text
            assert seen == ["private-one"]
            assert (await client.get(url + "/results", headers=other)).status_code == 404
            packet = await client.get(url + "/results", headers=headers)
            assert packet.json()["output"] == {"1": "private-result"}
            assert packet.json()["batch"]["items"][0]["tokens"] == 7
            sealed = await cache.get(key + ":result:1")
            assert isinstance(sealed, bytes) and b"private" not in sealed
    finally:
        release.set()
        await cache.aclose()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "batches/files"),
        ("POST", "batches/files/id/submit"),
        ("GET", "batches/id/results"),
        ("POST", "batches"),
        ("GET", "batches/id"),
        ("POST", "batches/id/cancel"),
        ("POST", "agent"),
        ("POST", "mcp"),
        ("POST", "a2a/chat/message/send"),
    ],
)
async def test_customer_tools_require_one_direct_non_master_token(
    method: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gateway_ext.launch import install_inference_tools

    app = FastAPI()
    install_inference_tools(app)
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-installation")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        url = "/v1/shuheng/" + path
        token = ("authorization", "Bearer sk-client")
        for headers, status in [
            ([], 401),
            ([token, token], 401),
            ([token, ("x-api-key", "sk-other")], 401),
            ([("authorization", "Bearer sk-installation")], 403),
        ]:
            response = await client.request(method, url, headers=headers, json={})
            assert response.status_code == status
