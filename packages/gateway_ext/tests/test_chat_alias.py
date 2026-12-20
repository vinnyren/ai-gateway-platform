import json

import httpx
import pytest
from fastapi import FastAPI, Request

from gateway_ext import chat_alias


async def test_original_contract_sees_canonical_name(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    app.add_middleware(chat_alias.ChatAlias)
    monkeypatch.setattr(chat_alias, "aliases", lambda: {"entry": "primary"})

    @app.post("/v1/chat/completions")
    @app.post("/v1/messages")
    async def inspect_request(request: Request) -> dict[str, object]:
        body = await request.body()
        return {
            "data": json.loads(body),
            "length_ok": str(len(body)) == request.headers["content-length"],
            "auth": request.headers["authorization"],
        }

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        for path, source, target in [
            ("chat/completions", "entry", "primary"),
            ("chat/completions", "other", "other"),
            ("messages", "entry", "entry"),
        ]:
            body = {"model": source, "messages": [{"role": "user", "content": "entry"}]}
            data = (
                await client.post(
                    "/v1/" + path, json=body, headers={"Authorization": "Bearer unchanged"}
                )
            ).json()
            assert data == dict(
                data={**body, "model": target}, length_ok=True, auth="Bearer unchanged"
            )
    for body_raw in (b"bad json", b"[]", b'{"model":null}', b'{"model":"entry","temperature":NaN}'):
        assert chat_alias.canonical(body_raw, {"entry": "primary"}) == body_raw
