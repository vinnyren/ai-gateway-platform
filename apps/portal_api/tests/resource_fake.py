"""API 浏览器测试专用。只返回无凭据的本地资源，与绑定的代理契约测试分开。"""

import uuid
from typing import Any

import httpx


class ResourceFake:
    def __init__(self) -> None:
        self.docs: dict[str, list[dict[str, Any]]] = {
            p: []
            for p in (
                "/v1/agents",
                "/v1/mcp/server",
                "/v1/mcp/toolset",
                "/guardrails",
                "/config/pass_through_endpoint",
                "/policies",
            )
        }
        self.docs["/guardrails"].append(
            dict(
                guardrail_name="system_safety",
                guardrail_id="safety",
                litellm_params={
                    "guardrail": "litellm_content_filter",
                    "mode": "pre_call",
                    "default_on": True,
                },
            )
        )

    def handle(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response | None:
        path = request.url.path
        method = request.method
        fixed = {
            "/policies/list": {"policies": self.docs["/policies"]},
            "/agent/daily/activity/aggregated": {
                "metadata": {
                    "total_api_requests": 68,
                    "total_tokens": 10980,
                    "total_failed_requests": 1,
                    "total_spend": 0.32,
                }
            },
            "/health/readiness": {"status": "healthy"},
            "/health/backlog": {
                "queued_requests": 0,
                "in_flight_requests": 2,
                "admitted_requests": 313,
                "rejected_requests": 3,
            },
            "/health/latest": {"total_models": 6},
            "/guardrails/usage/overview": {
                "totalRequests": 287,
                "totalBlocked": 6,
                "rows": [
                    dict(
                        name="gw_safety", requestsEvaluated=80, avgLatency=12, failRate=0.02, cost=0
                    )
                ],
            },
            "/v1/mcp/server/health": [],
            "/v1/mcp/tools": {"tools": []},
            "/v2/guardrails/list": {"guardrails": self.docs["/guardrails"]},
        }
        if path == "/openapi.json":
            groups = {
                "文本生成": ["chat/completions", "responses", "messages", "completions"],
                "向量与搜索": ["embeddings", "rerank", "search", "vector_stores"],
                "多模态": ["images/generations", "audio/speech", "audio/transcriptions", "videos"],
                "离线任务": ["batches", "files", "fine_tuning/jobs", "evals"],
            }
            paths = {
                "/v1/" + p: {"post": {"tags": [tag], "summary": p}}
                for tag, lst in groups.items()
                for p in lst
            }
            paths.update({k: {"get": {"tags": ["管理"]}} for k in self.docs})
            return httpx.Response(
                200, json={"info": {"version": "1.113.3 · 演示子集"}, "paths": paths}
            )
        if path in fixed:
            return httpx.Response(200, json=fixed[path])
        if path == "/guardrails/apply_guardrail":
            rule = next(
                r for r in self.docs["/guardrails"] if r["guardrail_name"] == body["guardrail_name"]
            )
            result = body["text"]
            for word in rule["litellm_params"].get("blocked_words", []):
                if word["keyword"] in result:
                    if word["action"] == "BLOCK":
                        return httpx.Response(400, json={"error": "Content blocked"})
                    result = result.replace(word["keyword"], "***")
            return httpx.Response(200, json={"response_text": result})
        for base, name in zip(
            self.docs,
            ["agent_id", "server_id", "toolset_id", "guardrail_id", "id", "policy_id"],
            strict=True,
        ):
            if path != base and not path.startswith(base + "/"):
                continue
            data = self.docs[base]
            if method == "GET":
                return httpx.Response(200, json=data if name != "id" else {"endpoints": data})
            item = body.get("guardrail", body)
            identifier = (
                item.get(name)
                or request.url.params.get("endpoint_id")
                or (path.split("/")[-1] if path != base else str(uuid.uuid4()))
            )
            data[:] = [r for r in data if r[name] != identifier]
            if method != "DELETE":
                data.append({**item, name: identifier})
            return httpx.Response(200, json={"ok": True})
        return None
