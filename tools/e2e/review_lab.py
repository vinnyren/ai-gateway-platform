"""本机审核实验。管理请求走实际网关探测路由，客户测试走已发布策略和实际事件流。"""

import os
import secrets
import uuid
from types import SimpleNamespace
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from litellm.proxy._types import ProxyException
from litellm.types.utils import ModelResponse
from portal_fakes import FakeLiteLLM

from gateway_ext.content_screening import snapshot
from gateway_ext.moderation import ModerationGate, ModerationPublisher
from gateway_ext.routing_policy import endpoints
from gw_contracts.moderation import KeywordModerator


class ReviewLab(FakeLiteLLM):
    def __init__(self) -> None:
        super().__init__()
        port = int(os.environ["E2E_REVIEW_PORT"])
        os.environ["GATEWAY_CONTENT_REVIEW_URL"] = f"http://127.0.0.1:{port}/review"
        os.environ.pop("GATEWAY_CONTENT_REVIEW_TOKEN", None)
        self.key = secrets.token_hex(32)
        os.environ["LITELLM_MASTER_KEY"] = self.key
        self.gateway = FastAPI()
        self.gateway.include_router(endpoints(None))

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/gw/moderation/probe":
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.gateway), base_url="http://gateway.test"
            ) as gateway:
                return await gateway.post(
                    request.url.path, headers={"Authorization": f"Bearer {self.key}"}
                )
        return await super()._handle(request)

    def mount(self, app: FastAPI, valkey: Any) -> None:
        @app.post("/e2e/review/{org}")
        async def exercise(org: uuid.UUID) -> dict[str, Any]:
            gate = ModerationGate(
                KeywordModerator(valkey), ModerationPublisher(valkey), policy=await snapshot(valkey)
            )
            auth = SimpleNamespace(
                metadata={"kind": "customer", "gw_customer_org_id": str(org), "token_id": "lab"}
            )
            data = {
                "litellm_call_id": uuid.uuid4().hex,
                "model": "e2e-chat",
                "input": "我叫林小舟。",
            }
            try:
                await gate.check_input(auth, data)
                reply = ModelResponse(
                    choices=[{"message": {"role": "assistant", "content": "这是内部草案。"}}]
                )
                await gate.check_output(auth, data, reply)
            except ProxyException as exc:
                raise HTTPException(int(exc.code), exc.type) from exc
            return {
                "masked": data["input"] == "[内容已隐藏]",
                "filtered": reply.choices[0].finish_reason == "content_filter",
            }
