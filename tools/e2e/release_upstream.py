"""模型发布端到端替身。仅在独立测试台使用。"""

import json
import uuid
from typing import Any, Literal

import httpx
from fastapi import FastAPI

from portal_api.models import Department


def mount_release_upstream(app: FastAPI, admin: Any) -> None:
    def trial(request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content)
        if data["model"] == "timeout":
            raise httpx.ReadTimeout("injected")
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(
                200,
                json={
                    "model": data["model"],
                    "usage": {"prompt_tokens": 6, "total_tokens": 6},
                    "data": [
                        {"index": i, "embedding": [0.01] * data["dimensions"]}
                        for i, _ in enumerate(data["input"])
                    ],
                },
            )
        if request.url.path.endswith("/rerank"):
            return httpx.Response(
                200,
                json={
                    "model": data["model"],
                    "usage": {"prompt_tokens": 10, "total_tokens": 10},
                    "results": [
                        {"index": i, "relevance_score": float(i)}
                        for i in reversed(range(len(data["documents"])))
                    ],
                },
            )
        chunk = {
            "model": data["model"],
            "usage": {"prompt_tokens": 31, "completion_tokens": 7, "total_tokens": 38},
            "choices": [
                {"delta": {"tool_calls": [{"function": {"name": "ping", "arguments": "{}"}}]}}
            ],
        }
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
        )

    app.state.model_trial_transport = httpx.MockTransport(trial)

    @app.post("/e2e/release-group")
    async def test_group() -> dict[str, str]:
        key = uuid.uuid4()
        async with app.state.sessionmaker.begin() as session:
            session.add(Department(id=key, name=f"试跑-{key}"))
        return {"id": str(key)}

    @app.post("/e2e/release-fault/{name}/{fault}")
    async def inject(name: str, fault: Literal["drift", "write"]) -> dict[str, str]:
        if fault == "drift":
            admin.deployments[name]["litellm_params"]["model"] = "openai/unexpected"
        else:
            admin.fail_next["/model/update"] = 500
        return {"fault": fault}
