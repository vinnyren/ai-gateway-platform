"""用 MCP 官方 Python 客户端联调，仅访问进程内的合成模型。

运行 uv run --with mcp==1.30.0 python tools/e2e/agent_mcp_sdk.py
"""

import asyncio

import httpx
from fastapi import FastAPI, Request
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from gateway_ext import harness
from gateway_ext.agent_bridge import endpoints

app = FastAPI()
app.include_router(endpoints())


@app.get("/v1/models")
async def list_models(request: Request) -> dict[str, object]:
    assert request.headers["authorization"] == "Bearer sk-test"
    return {"data": [{"id": "sample"}]}


@app.post("/v1/chat/completions")
async def answer(request: Request) -> dict[str, object]:
    assert request.headers["authorization"] == "Bearer sk-test"
    assert harness.active.get() == "mcp"
    data = await request.json()
    assert data["messages"][0]["content"] == "test"
    return {
        "choices": [{"message": {"content": "sandbox response"}}],
        "usage": {"total_tokens": 21},
    }


async def main() -> None:
    async with (
        asyncio.timeout(10),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            headers={"authorization": "Bearer sk-test"},
            base_url="http://test",
        ) as c,
        streamable_http_client("http://test/v1/shuheng/mcp", http_client=c) as (
            reader,
            writer,
            _,
        ),
        ClientSession(reader, writer) as session,
    ):
        info = await session.initialize()
        print(info.protocolVersion, info.serverInfo)
        tools = await session.list_tools()
        print([t.name for t in tools.tools])
        answer = await session.call_tool("shuheng_generate", {"model": "sample", "prompt": "test"})
        assert not answer.isError and answer.content[0].text == "sandbox response"
        print(answer.meta)


if __name__ == "__main__":
    asyncio.run(main())
