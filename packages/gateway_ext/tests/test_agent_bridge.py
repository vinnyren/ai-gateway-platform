"""模型工具和 A2A 的独立协议客户端、鉴权边界和归属标签。"""

from typing import Any

import httpx
from fastapi import FastAPI, Request
from starlette.responses import JSONResponse

from gateway_ext import agent_bridge, harness


async def test_local_tools_share_gate_and_isolate_accounting() -> None:
    app = FastAPI()
    app.include_router(agent_bridge.endpoints())
    calls = []
    root = "/v1/shuheng/"
    expected = "Bearer sk-sandbox"

    @app.get("/v1/models")
    async def models(req: Request) -> JSONResponse:
        if req.headers.get("authorization") != expected:
            return JSONResponse({}, status_code=401)
        return JSONResponse({"data": [{"id": "small/chat"}]})

    @app.post("/v1/chat/completions")
    async def chat(req: Request) -> JSONResponse:
        data = await req.json()
        assert req.headers["authorization"] == expected
        assert data["model"] == "small/chat" and data["stream"] is False
        assert set(data) == {"model", "messages", "max_tokens", "stream"}
        calls.append(harness.labelled(("org-a",)))
        if data["messages"][0]["content"] == "blocked":
            return JSONResponse(
                {"internal": "private"}, status_code=429, headers={"retry-after": "2"}
            )
        return JSONResponse(
            {"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 9}},
            headers={"x-request-id": "request-1"},
        )

    harness.samples.clear()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as c:
        assert (await c.post(root + "agent", json={})).status_code == 401
        assert (
            await c.post(root + "mcp", headers={"authorization": "Bearer sk-other"})
        ).status_code == 403
        c.headers["authorization"] = expected

        async def mcp(method: str, **params: Any) -> Any:
            return (
                await c.post(
                    root + "mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                )
            ).json()

        hello = await mcp("initialize", protocolVersion="2025-06-18")
        assert hello["result"]["protocolVersion"] == "2025-06-18"
        tools = (await mcp("tools/list"))["result"]["tools"]
        assert tools[0]["inputSchema"]["properties"]["model"]["enum"] == ["small/chat"]
        fields = {"model": "small/chat", "prompt": "hello"}
        invalid = await mcp(
            "tools/call",
            name="shuheng_generate",
            arguments=fields | {"api_base": "https://bad.invalid"},
        )
        assert invalid["error"]["code"] == -32602 and not calls
        response = await mcp("tools/call", name="shuheng_generate", arguments=fields)
        assert response["result"]["content"] == [{"type": "text", "text": "ok"}]
        assert response["result"]["_meta"]["shuheng/tokens"] == 9
        assert (await c.post(root + "agent", json=fields | {"model": "other"})).status_code == 403
        agent = await c.post(root + "agent", json=fields)
        assert agent.json()["answer"] == "ok"
        assert agent.headers["x-shuheng-harness"] == "agent"
        packet = {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "message/send",
            "params": {"message": {"role": "user", "parts": [{"kind": "text", "text": "hello"}]}},
        }
        a2a = await c.post(root + "a2a/small/chat/message/send", json=packet)
        assert a2a.json()["result"]["parts"] == [{"kind": "text", "text": "ok"}]
        assert calls == [("gateway." + k, "org-a") for k in ("mcp", "agent", "a2a")]
        limited = await c.post(root + "agent", json=fields | {"prompt": "blocked"})
        assert limited.status_code == 429 and "private" not in limited.text
        assert limited.headers["retry-after"] == "2"
        assert harness.active.get() is None
        rows = {r["kind"]: r for r in harness.summary()}
        assert rows["agent"] == {"kind": "agent", "tokens": 9, "requests": 2, "failures": 1}
    harness.samples.clear()
