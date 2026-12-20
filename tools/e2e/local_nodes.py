"""Two private Unix listeners and a model adapter. Only a fixed request to local llama.cpp.

No external address, tunnel, user-supplied content, personal account or proxy configuration.
Capabilities live in memory only, so service restarts invalidate any unfinished session.
"""

import asyncio
import os
import secrets
import time
from pathlib import Path
from typing import Any, Literal

import httpx
import uvicorn
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["new", "verify", "run", "stop", "start", "invalidate", "retire", "status"]
    marker: str = Field(max_length=64)
    node: Literal["a", "b"]
    slot: Literal[1, 2] = 1
    request_id: str = Field(default="", max_length=96)


class Nodes:
    def __init__(self, sockets: Path, state: Path):
        self.base = sockets
        self.model = os.getenv("E2E_WEIGHT_ALIAS", "")
        self.port = int(os.getenv("E2E_WEIGHT_PORT", "0"))
        self.key = (
            Path(os.environ["E2E_MODEL_KEY_FILE"]).read_text().strip()
            if os.getenv("E2E_MODEL_KEY_FILE")
            else ""
        )
        self.servers: dict[str, tuple[uvicorn.Server, asyncio.Task[None]]] = {}
        self.keys: dict[int, str] = {}
        self.marker = ""
        self.expires = 0.0
        self.last: tuple[str, dict[str, Any]] | None = None
        self.lock = asyncio.Lock()

    def private(self, name: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(self.base / name)),
            base_url="http://local",
            timeout=18,
            trust_env=False,
        )

    async def listen(self, name: str, app: FastAPI) -> None:
        if name in self.servers:
            return
        sock = self.base / name
        sock.unlink(missing_ok=True)
        server = uvicorn.Server(
            uvicorn.Config(app, uds=str(sock), log_level="error", access_log=False, lifespan="off")
        )
        task = asyncio.create_task(server.serve())
        self.servers[name] = (server, task)
        for _ in range(100):
            if server.started:
                return
            await asyncio.sleep(0.02)
        raise RuntimeError("private service unavailable")

    async def stop(self, name: str) -> None:
        if name in self.servers:
            server, task = self.servers.pop(name)
            server.should_exit = True
            await task
            (self.base / name).unlink(missing_ok=True)

    def expire(self) -> None:
        # Enforce the lifetime independently of the portal's wall clock and approval state.
        if self.keys and time.monotonic() >= self.expires:
            self.keys.clear()
            self.last = None

    def peer(self, name: str) -> FastAPI:
        app = FastAPI(openapi_url=None)

        @app.post("/check")
        async def check(c: Command, authorization: str = Header()) -> dict[str, Any]:
            self.expire()
            key = self.keys.get(c.slot)
            if (
                not key
                or not secrets.compare_digest("Bearer " + key, authorization)
                or c.marker != self.marker
                or name != c.node
            ):
                raise HTTPException(403)
            # Each private listener has exactly one possible destination.
            async with self.private("adapter") as adapter:
                res = await adapter.post(
                    "/completion",
                    json={"action": c.action},
                    headers={"Authorization": authorization},
                )
                res.raise_for_status()
                return {"node": name, **res.json()}

        return app

    async def start(self) -> None:
        adapter = FastAPI(openapi_url=None)

        @adapter.post("/completion")
        async def completion(body: dict[str, str], authorization: str = Header()) -> dict[str, Any]:
            self.expire()
            if not any(
                secrets.compare_digest("Bearer " + key, authorization) for key in self.keys.values()
            ):
                raise HTTPException(403)
            if not self.key or not self.model or not 1024 <= self.port <= 65535:
                raise HTTPException(503)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{self.port}/v1/",
                headers={"Authorization": "Bearer " + self.key},
                trust_env=False,
                timeout=15,
            ) as upstream:
                if body["action"] == "verify":
                    res = await upstream.get("models")
                    res.raise_for_status()
                    if self.model not in {r["id"] for r in res.json()["data"]}:
                        raise HTTPException(409)
                    return {"model": self.model, "tokens": 0}
                res = await upstream.post(
                    "chat/completions",
                    json=dict(
                        model=self.model,
                        messages=[{"role": "user", "content": "Reply OK."}],
                        max_tokens=3,
                        temperature=0,
                    ),
                )
                res.raise_for_status()
                data = res.json()
                count = int(data["usage"]["total_tokens"])
                if not data["choices"] or count < 1:
                    raise HTTPException(409)
                return {"tokens": count, "model": self.model}

        await self.listen("adapter", adapter)
        for name in ("a", "b"):
            await self.listen(name, self.peer(name))
        app = FastAPI(openapi_url=None)

        @app.post("/action")
        async def action(c: Command) -> dict[str, Any]:
            async with self.lock:
                self.expire()
                if self.last and c.request_id and self.last[0] == c.request_id:
                    return self.last[1]
                out = await self.perform(c)
                if c.request_id:
                    self.last = (c.request_id, out)
                return out

        await self.listen("controller", app)

    async def perform(self, c: Command) -> dict[str, Any]:
        self.expire()
        if c.action == "new":
            self.expires = time.monotonic() + 3600
            self.marker = c.marker
            self.keys = {i: secrets.token_urlsafe(32) for i in (1, 2)}
        if c.action in ("invalidate", "retire") and c.marker == self.marker:
            self.keys.clear()
        if c.action == "stop":
            await self.stop(c.node)
        if c.action == "start":
            await self.listen(c.node, self.peer(c.node))
        live = [
            k
            for k, (s, t) in self.servers.items()
            if k in ("a", "b") and s.started and not t.done() and (self.base / k).exists()
        ]
        valid = bool(c.marker == self.marker and c.slot in self.keys)
        response: dict[str, Any] = {
            "available": bool(self.key and self.model),
            "live": live,
            "valid": valid,
            "ok": False,
        }
        if c.action in ("run", "verify") and valid and c.node in live:
            since = time.monotonic()
            try:
                async with self.private(c.node) as peer:
                    result = await peer.post(
                        "/check",
                        json=c.model_dump(),
                        headers={"Authorization": "Bearer " + self.keys[c.slot]},
                    )
                    result.raise_for_status()
                    data = result.json()
                    response.update(
                        ok=data["node"] == c.node,
                        model=data["model"],
                        tokens=data["tokens"],
                        ms=int((time.monotonic() - since) * 1000),
                    )
            except (httpx.HTTPError, ValueError, KeyError):
                pass
        return response

    async def close(self) -> None:
        for name in list(self.servers):
            await self.stop(name)
