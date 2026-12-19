"""实际 PostgreSQL、ClickHouse 与隔离 Valkey 上的检测、审批、回读、回滚。"""

import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import redis.asyncio as redis
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.lens_guard import GUARDS, LensGuard
from portal_api import approvals, audit, lens_policy, lens_sources

ROOT = "/api/v1/lens/intelligence"
BASE = "/api/v1/approvals"


async def observations(ch: ClickHouse, model: str) -> None:
    for i in range(8):
        current = i >= 4
        stamp = (datetime.now(UTC) - timedelta(hours=1 if current else 25)).strftime(
            "%Y-%m-%d %H:%M:%S.%f"
        )[:-3]
        row = {
            "occurred_at": stamp,
            "model": model,
            "principal_kind": "customer_org",
            "principal_id": "private-person",
            "token_id": "private-token",
            "call_id": f"private-{i}",
            "succeeded": not current,
            "duration_ms": 940 if current else 90,
        }
        await ch.insert(
            "usage_event", [row | {"cost_micros": 300 if current else 100, "cost_reported": i != 7}]
        )
        await ch.insert(
            "request_trace",
            [
                row
                | {
                    "kind": "request",
                    "request_id": str(i),
                    "error_code": "http_429" if current else "",
                }
            ],
        )
        await ch.insert(
            "lens_span",
            [
                {
                    "model": model,
                    "trace_id": f"{i + 1:032x}",
                    "span_id": f"{i + 1:016x}",
                    "session_ref": "a" * 16,
                    "operation": "chat",
                    "duration_ms": row["duration_ms"],
                    "failed": current,
                    "started_at": stamp,
                    "cost_micros": None if i == 7 else 5,
                }
            ],
        )


async def test_sources(
    ch: ClickHouse,
    report_client: httpx.AsyncClient,
    idp: FakeIdP,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await observations(ch, "price-model")
    client = report_client
    for user in (idp.customer_headers("admin"), idp.headers("d", ["dept_admin"])):
        assert (await client.get(ROOT, headers=user)).status_code == 403
    h = idp.headers("ops", ["operations"])
    res = await client.get(ROOT, headers=h)
    assert res.status_code == 200, res.text
    data = res.json()["analysis"]
    assert {x["source"]: x["state"] for x in data["sources"]} == {
        "Prometheus": "unconfigured",
        "Langfuse": "unconfigured",
        "Lens 评测": "empty",
        "usage": "ok",
        "gateway": "ok",
        "otel": "ok",
        "会话": "ok",
    }, data
    assert "private-" not in res.text
    [group] = data["sessions"]
    assert (group["steps"], group["failed"], group["missing"]) == (4, 4, 1)
    alerts = [r for r in data["metrics"] if r["state"] == "alert"]
    assert {r["kind"] for r in alerts} == {"latency", "failure", "cost"}
    [cost] = [r for r in alerts if r["kind"] == "cost"]
    assert cost["missing"] == 1 and cost["value"] == 300 and cost["baseline"] == 100
    assert any(r["source"] == "gateway" and "http_429" in r["detail"] for r in alerts)
    for k, v in {
        "LANGFUSE_URL": "https://traces.invalid",
        "LANGFUSE_SECRET_KEY": "secret-local",
        "LANGFUSE_PUBLIC_KEY": "pk-local",
        "PROMETHEUS_URL": "https://prom.invalid",
    }.items():
        monkeypatch.setenv("PORTAL_LENS_" + k, v)

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.host == "traces.invalid":
            assert "authorization" in req.headers and req.url.params["name"] == "quality"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "traceId": f"{i + 1:032x}",
                            "name": "quality",
                            "comment": "private-comment",
                            "value": 0.6 if i >= 4 else 1,
                        }
                        for i in range(8)
                    ]
                },
            )
        assert "authorization" not in req.headers and "gw_trace_dropped" in req.url.params["query"]
        return httpx.Response(
            200, json={"status": "success", "data": {"result": [{"value": [0, "1.5"]}]}}
        )

    constructor = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: constructor(transport=httpx.MockTransport(respond), **kw)
    )
    res = await client.get(ROOT, headers=h)
    data = res.json()["analysis"]
    assert "private-" not in res.text and "secret-local" not in res.text
    assert data["sources"][0]["state"] == "partial"
    assert {r["kind"] for r in data["metrics"] if r["state"] == "alert"} == {
        "latency",
        "failure",
        "cost",
        "quality",
    }
    [quality] = [r for r in data["metrics"] if r["kind"] == "quality"]
    assert quality["value"] == 60 and quality["baseline"] == 100


async def test_degraded_sources(
    client: httpx.AsyncClient, idp: FakeIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PORTAL_LENS_PROMETHEUS_URL", "https://invalid.example")

    async def unavailable(*args: Any, **kwargs: Any) -> None:
        raise httpx.ConnectError("private-url")

    monkeypatch.setattr(lens_sources, "_read", unavailable)
    response = await client.get(ROOT, headers=idp.headers("ops", ["operations"]))
    assert response.status_code == 200 and "private-url" not in response.text
    assert not response.json()["proposals"]
    assert response.json()["analysis"]["sources"][0]["state"] == "unavailable"


@pytest.fixture
async def guards_env(monkeypatch: pytest.MonkeyPatch) -> str:
    value = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not value:
        pytest.skip("需要独立测试 Valkey")
    monkeypatch.setenv("PORTAL_GATEWAY_VALKEY_URL", value)
    return value


async def test_approval_and_rollback(
    guards_env: str,
    litellm: FakeLiteLLM,
    monkeypatch: pytest.MonkeyPatch,
    ch: ClickHouse,
    report_client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    model = "test-" + uuid.uuid4().hex
    await observations(ch, model)
    c = report_client
    maker = idp.headers("maker", ["platform_admin"])
    checker = idp.headers("checker", ["platform_admin"])
    ops = idp.headers("ops", ["operations"])
    report = (await c.get(ROOT, headers=maker)).json()
    [p] = [p for p in report["proposals"] if p["signal"]["kind"] == "cost"]
    body = {
        "model": model,
        "hours": 24,
        "version": 0,
        "action": "adopt",
        "until": p["until"],
        "fingerprint": p["fingerprint"],
        "reason": "核验输出成本",
    }
    submit = ROOT + "/decisions"
    assert (await c.post(submit, headers=ops, json=body)).status_code == 403
    assert (await c.post(submit, headers=maker, json=body | {"rules": {}})).status_code == 422
    assert (await c.post(submit, headers=maker, json=body | {"version": 1})).status_code == 409
    expired = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    assert (await c.post(submit, headers=maker, json=body | {"until": expired})).status_code == 409
    discard = body | {
        "action": "dismiss",
        "fingerprint": next(
            p["fingerprint"] for p in report["proposals"] if p["signal"]["kind"] == "latency"
        ),
    }
    assert (await c.post(submit, headers=maker, json=discard)).json() == {"approval_id": None}
    assert (await c.post(submit, headers=maker, json=discard)).status_code == 409
    first = await c.post(submit, headers=maker, json=body)
    assert first.status_code == 201, first.text
    assert (await c.post(submit, headers=maker, json=body)).status_code == 409
    url = BASE + "/" + first.json()["approval_id"] + "/approve"
    restricted = idp.headers("legal", ["compliance"])
    assert (await c.get(BASE, headers=restricted)).json() == []
    assert (await c.get(url.removesuffix("/approve"), headers=restricted)).status_code == 403
    assert (await c.post(url, headers=maker, json={})).status_code == 403
    assert (await c.post(url, headers=ops, json={})).status_code == 403
    async with redis.from_url(guards_env) as client:
        try:
            assert not await client.hget(GUARDS, model)
            result = await c.post(url, headers=checker, json={})
            assert result.status_code == 200 and result.json()["status"] == "applied", result.text
            assert (await c.post(url, headers=checker, json={})).status_code == 409
            v1 = LensGuard.model_validate_json(await client.hget(GUARDS, model) or b"")
            assert v1.version == 1 and v1.rules.output_tokens == 2048
            history = (await c.get(ROOT, headers=ops)).json()["history"]
            assert history[0]["deployed"] is True
            undo = {"model": model, "version": 1, "restore_version": 0, "reason": "成本已修复"}
            for action in ("reject", "approve"):
                back = await c.post(ROOT + "/rollbacks", headers=maker, json=undo)
                assert back.status_code == 201, back.text
                assert LensGuard.model_validate_json(await client.hget(GUARDS, model) or b"") == v1
                path = BASE + "/" + back.json()["approval_id"] + "/" + action
                if action == "reject":
                    result = await c.post(path, headers=checker, json={"note": "驳回本次申请"})
                    assert result.status_code == 200 and result.json()["status"] == "rejected"
                    continue

                async def unavailable(*args: Any) -> bool:
                    raise redis.ConnectionError("断连")

                with monkeypatch.context() as m:
                    m.setattr(lens_policy, "publish_guard", unavailable)
                    result = await c.post(path, headers=checker, json={"note": "复核完成"})
                assert result.status_code == 200 and result.json()["status"] == "approved"
                assert LensGuard.model_validate_json(await client.hget(GUARDS, model) or b"") == v1
                assert (
                    await approvals.reapply_approved(
                        sessionmaker, litellm.admin(), gateway_valkey_url=guards_env
                    )
                ) == (1, 0)
            assert (await c.post(ROOT + "/rollbacks", headers=maker, json=undo)).status_code == 409
            v2 = LensGuard.model_validate_json(await client.hget(GUARDS, model) or b"")
            assert v2.version == 2 and v2.rules.output_tokens is None
            async with sessionmaker() as session:
                assert (await audit.verify_chain(session)).ok
                assert await session.scalar(text("SELECT count(*) FROM lens_guard")) == 2
        finally:
            await client.hdel(GUARDS, model)


async def test_eval_quality_and_small_samples(
    report_client: httpx.AsyncClient, idp: FakeIdP, ch: ClickHouse
) -> None:
    c = report_client
    maker = idp.headers("maker", ["platform_admin"])
    model = "math-model"
    prompt = {"name": "math", "model": model, "temperature": 0, "template": "{{input}}"}
    a, b = [
        (
            await c.post(
                "/api/v1/lens/prompts",
                headers=maker,
                json=prompt | {"template": prefix + "{{input}}"},
            )
        ).json()["id"]
        for prefix in ("a", "b")
    ]
    case = (
        await c.post(
            "/api/v1/lens/cases",
            headers=maker,
            json={"dataset": "math", "sample": "2+2", "expected": "4"},
        )
    ).json()["id"]
    answer = {"answer": "4", "cost_micros": None, "duration_ms": 2}
    response = await c.post(
        "/api/v1/lens/evaluations",
        headers=maker,
        json={
            "baseline_id": a,
            "candidate_id": b,
            "dataset": "math",
            "mode": "offline",
            "min_quality": 80,
            "pairs": [
                {
                    "case_id": case,
                    "baseline": answer,
                    "candidate": answer | {"answer": "private-wrong"},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    await ch.insert(
        "usage_event",
        [
            {
                "model": model,
                "cost_reported": False,
                "succeeded": True,
                "occurred_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            }
        ],
    )
    response = await c.get(ROOT, headers=maker)
    assert response.status_code == 200 and "private" not in response.text
    [p] = response.json()["proposals"]
    assert p["signal"]["kind"] == "quality" and p["signal"]["source"] == "eval-offline"
    assert p["signal"]["value"] == 0 and p["signal"]["baseline"] == 100
    assert p["rules"]["paused"]
    [row] = [r for r in response.json()["analysis"]["metrics"] if r["kind"] == "cost"]
    assert row["state"] == "insufficient" and row["missing"] == 1 and row["value"] is None
