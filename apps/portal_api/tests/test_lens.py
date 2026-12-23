"""真实 PostgreSQL / ClickHouse，预算网关使用进程内替身。"""

import gzip
import hashlib
import json
import time
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from portal_fakes import FakeIdP
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from portal_api import audit, lens_eval
from portal_api.lens_worker import tick

ROOT = "/api/v1/lens"
TRACE = "1" * 32
SPAN = "2" * 16
OTLP = ROOT + "/v1/traces"


def sample() -> dict[str, object]:
    now = time.time_ns() - 10_000_000_000
    base = {
        "traceId": TRACE,
        "spanId": SPAN,
        "name": "private-name",
        "startTimeUnixNano": str(now),
        "endTimeUnixNano": str(now + 8_000_000_000),
        "events": [{"name": "gen_ai.user.message", "message": "private-message"}],
        "attributes": [
            {"key": "gen_ai.request.model", "value": {"stringValue": "demo-llm"}},
            {"key": "session.id", "value": {"stringValue": "private-id"}},
            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "32"}},
            {"key": "gateway.cost_micros", "value": {"intValue": "12345"}},
            {"key": "gen_ai.prompt", "value": {"stringValue": "private-prompt"}},
        ],
        "status": {"code": 2, "message": "private-failure"},
    }
    tools = [
        {
            **base,
            "spanId": str(i) * 16,
            "parentSpanId": SPAN,
            "status": {"code": 1},
            "endTimeUnixNano": str(now + 1_000_000),
            "attributes": [{"key": "gen_ai.tool.name", "value": {"stringValue": "search"}}],
        }
        for i in (3, 4, 5)
    ]
    return {"resourceSpans": [{"scopeSpans": [{"spans": [base, *tools]}]}]}


async def test_session_root_scoped_search(report_client: httpx.AsyncClient, idp: FakeIdP) -> None:
    c = report_client
    admin = idp.headers("admin", ["platform_admin"])
    query = ROOT + "/traces"

    def session_ref(tenant: str) -> str:
        label = hashlib.sha256(b"private-id").hexdigest()[:16]
        return hashlib.sha256(f"{tenant}/{label}".encode()).hexdigest()[:16]

    tenant = "a" * 16
    ref = session_ref(tenant)
    # A different tenant intentionally uses the same conversation ID and a matching trace prefix.
    for key, owner in ((TRACE, tenant), ("2" * 32, tenant), (ref + "3" * 16, "b" * 16)):
        document: Any = sample()
        spans = document["resourceSpans"][0]["scopeSpans"][0]["spans"]
        for span in spans:
            span["traceId"] = key
        spans[0]["attributes"].append(
            {"key": "gateway.tenant_ref", "value": {"stringValue": owner}}
        )
        assert (await c.post(OTLP, headers=admin, json=document)).status_code == 200
    params = {"q": ref, "session_only": "true"}
    result = await c.get(query, params=params, headers=admin)
    assert result.status_code == 200, result.text
    assert {row["trace_id"] for row in result.json()} == {TRACE, "2" * 32}
    assert all(row["steps"] == 4 and row["session_ref"] == ref for row in result.json())
    assert (await c.get(query, params={**params, "q": ref[:8]}, headers=admin)).status_code == 422
    for who in (idp.customer_headers("admin"), idp.headers("d", ["dept_admin"])):
        assert (await c.get(query, params=params, headers=who)).status_code == 403
        assert (await c.get(query + "/" + TRACE, headers=who)).status_code == 403


async def test_lens_ingest_review_schedule(
    report_client: httpx.AsyncClient,
    idp: FakeIdP,
    ch: ClickHouse,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    c = report_client
    admin = idp.headers("admin", ["platform_admin"])
    ops = idp.headers("ops", ["operations"])
    for headers in (idp.customer_headers("admin"), idp.headers("d", ["dept_admin"])):
        assert (await c.get(ROOT + "/traces", headers=headers)).status_code == 403
    assert (await c.post(OTLP, headers=ops, json=sample())).status_code == 403
    payload = sample()
    for _ in range(2):
        result = await c.post(OTLP, headers=admin, json=payload)
        assert result.status_code == 200, result.text
    raw = await ch.query("SELECT * FROM lens_span FINAL")
    assert len(raw) == 4 and "private" not in json.dumps(raw)
    report = await c.get(
        ROOT + "/traces", params={"model": "demo-llm", "errors": True}, headers=ops
    )
    assert report.status_code == 200, report.text
    assert report.json()[0]["steps"] == 4
    detail = await c.get(ROOT + "/traces/" + TRACE, headers=ops)
    assert detail.status_code == 200, detail.text
    step = detail.json()[0]
    assert step["roles"] == ["user"] and step["cost_micros"] == 12345 and step["input_tokens"] == 32
    assert step["duration_ms"] == 8000 and "private" not in detail.text
    data = {"trace_id": TRACE, "span_id": SPAN, "category": "quality"}
    assert (
        await c.post(ROOT + "/signals", headers=admin, json=data | {"span_id": "a" * 16})
    ).status_code == 404
    signal = await c.post(ROOT + "/signals", headers=admin, json=data)
    assert signal.json()["model"] == "demo-llm"
    rule = {"hours": 24, "slow_ms": 1000, "model": "demo-llm"}
    r = await c.post(ROOT + "/investigations", headers=admin, json=rule)
    assert r.status_code == 200, r.text
    assert {x["category"] for x in r.json()["findings"]} == {"error", "loop", "slow"}
    assert r.json()["reviewed"] == 1
    job = await c.post(ROOT + "/schedules", headers=admin, json=rule)
    assert job.status_code == 200, job.text
    async with sessionmaker() as session:
        assert await tick(session, ch)
        assert not await tick(session, ch)
        assert (await session.scalar(text("SELECT count(*) FROM lens_signal"))) == 4
        assert (await audit.verify_chain(session)).ok
    reports = (await c.get(ROOT + "/investigations", headers=ops)).json()["investigations"]
    assert reports[0]["schedule_id"] == job.json()["id"]
    assert len((await c.get(ROOT + "/signals", headers=ops)).json()) == 4
    assert "private" not in json.dumps(reports)


async def test_lens_otlp_proto_and_gateway(
    report_client: httpx.AsyncClient, idp: FakeIdP, ch: ClickHouse
) -> None:
    c = report_client
    h = idp.headers("admin", ["platform_admin"])
    req = ExportTraceServiceRequest()
    span = req.resource_spans.add().scope_spans.add().spans.add()
    span.trace_id = bytes.fromhex(TRACE)
    span.span_id = bytes.fromhex(SPAN)
    span.start_time_unix_nano = time.time_ns() - 10000000
    span.end_time_unix_nano = time.time_ns()
    span.attributes.add(key="gen_ai.request.model").value.string_value = "sk-private"
    headers = h | {"Content-Type": "application/x-protobuf", "Content-Encoding": "gzip"}
    reply = await c.post(OTLP, headers=headers, content=gzip.compress(req.SerializeToString()))
    assert reply.status_code == 200 and reply.content == b""
    assert (await ch.query("SELECT model FROM lens_span FINAL")) == [{"model": ""}]
    assert (await c.post(OTLP, headers=headers, content=b"invalid")).status_code == 400
    assert (
        await c.post(OTLP, headers=headers, content=gzip.compress(b"x" * 2200000))
    ).status_code == 413
    assert (await c.post(OTLP, headers=h, json={"resourceSpans": [None]})).status_code == 400
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    row = {
        "kind": "request",
        "request_id": "private-request",
        "occurred_at": stamp,
        "attempt_id": "",
        "model": "gateway-model",
        "succeeded": True,
        "duration_ms": 200,
        "principal_kind": "customer_org",
        "principal_id": "private-user",
        "token_id": "private-key",
        "hold_id": "private-hold",
        "call_id": "private-call",
    }
    await ch.insert(
        "request_trace",
        [
            row,
            {
                **row,
                "kind": "attempt",
                "attempt_id": "private-attempt",
                "succeeded": False,
                "error_code": "http_429",
            },
        ],
    )
    await ch.insert(
        "usage_event",
        [
            {
                k: row[k]
                for k in (
                    "call_id",
                    "hold_id",
                    "principal_kind",
                    "principal_id",
                    "token_id",
                    "occurred_at",
                    "model",
                )
            }
            | {"cost_micros": 131, "cost_reported": True}
        ],
    )
    listing = await c.get(ROOT + "/traces", headers=h, params={"model": "gateway-model"})
    assert listing.status_code == 200, listing.text
    data = listing.json()[0]
    assert data["steps"] == 2 and data["source"] == "gateway" and data["failures"] == 1
    detail = await c.get(ROOT + "/traces/" + data["trace_id"], headers=h)
    assert detail.status_code == 200 and "private" not in detail.text
    assert detail.json()[0]["cost_micros"] == 131
    assert detail.json()[1]["parent_id"] == detail.json()[0]["span_id"]
    from portal_api.api.traffic_routes import _TENANT

    tenant = (await ch.query(f"SELECT {_TENANT} AS t FROM request_trace FINAL LIMIT 1"))[0]["t"]
    linked: Any = sample()
    spans = linked["resourceSpans"][0]["scopeSpans"][0]["spans"]
    for item in spans:
        item["traceId"] = "7" * 32
    attrs = spans[0]["attributes"]
    attrs.append({"key": "gateway.trace_ref", "value": {"stringValue": data["trace_id"]}})
    attrs.append({"key": "gateway.tenant_ref", "value": {"stringValue": "0" * 16}})
    assert (await c.post(OTLP, headers=h, json=linked)).status_code == 409
    attrs[-1]["value"]["stringValue"] = tenant
    sent = await c.post(OTLP, headers=h, json=linked)
    assert sent.status_code == 200, sent.text
    attrs.pop()
    attrs.pop()
    assert (await c.post(OTLP, headers=h, json=linked)).status_code == 409
    replay = ROOT + "/traces/" + "7" * 32 + "/replay"
    params = {"reason": "回放授权追踪"}
    assert (
        await c.post(replay, headers=idp.headers("ops", ["operations"]), json=params)
    ).status_code == 403
    import base64
    import hashlib

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    agent = idp.headers("audit", ["auditor"])
    ticket = await c.post(replay, headers=agent, json=params)
    assert ticket.status_code == 201, ticket.text
    key = ticket.json()
    path = replay + "/" + key
    assert (await c.post(path, headers=agent)).status_code == 403
    assert (
        await c.post("/api/v1/approvals/" + key + "/approve", headers=h, json={})
    ).status_code == 200
    assert (await c.post(path, headers=h)).status_code == 404
    packet = await c.post(path, headers=agent)
    assert packet.status_code == 200 and "private" not in packet.text, packet.text
    assert packet.headers["cache-control"] == "no-store"
    sealed = base64.b64decode(packet.json()["file"])
    opened = AESGCM(bytes.fromhex(packet.json()["key"])).decrypt(
        sealed[5:17], sealed[17:], sealed[:5]
    )
    manifest, steps = opened.split(b"\n", 1)
    assert b"private" not in opened and len(steps.splitlines()) == 6
    assert json.loads(manifest)["tenant_ref"] == tenant
    assert json.loads(manifest)["gateway_ref"] == data["trace_id"]
    assert json.loads(manifest)["digest"] == hashlib.sha256(steps).hexdigest()
    assert (await c.post(path, headers=agent)).status_code == 409
    assert (await c.get(replay, headers=agent)).json()[0]["status"] == "used"


async def test_lens_version_rollback_and_pr_gate(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    monkeypatch: pytest.MonkeyPatch,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    c = client
    h = idp.headers("admin", ["platform_admin"])
    read = idp.headers("ops", ["operations"])
    sha = "e" * 40
    prompt = {"name": "pr-" + sha, "model": "alpha", "temperature": 0, "template": "a {{input}}"}
    assert (await c.post(ROOT + "/prompts", headers=read, json=prompt)).status_code == 403
    invalid = await c.post(
        ROOT + "/prompts", headers=h, json=prompt | {"template": "sk-private-credential {{input}}"}
    )
    assert invalid.status_code == 422 and "credential" not in invalid.text
    first = await c.post(ROOT + "/prompts", headers=h, json=prompt)
    assert first.status_code == 200, first.text
    a = first.json()["id"]
    b = (
        await c.post(
            ROOT + "/prompts", headers=h, json=prompt | {"model": "beta", "template": "b {{input}}"}
        )
    ).json()["id"]
    live = ROOT + "/prompts/pr-" + sha + "/live"
    assert (await c.get(live, headers=read)).status_code == 404
    for old, new in [(None, a), (a, b), (b, a)]:
        release = await c.post(
            ROOT + "/releases", headers=h, json={"prompt_id": new, "previous_id": old}
        )
        assert release.status_code == 200 and (await c.get(live, headers=read)).json()["id"] == new
    stale = await c.post(ROOT + "/releases", headers=h, json={"prompt_id": b, "previous_id": None})
    assert stale.status_code == 409
    sample = {"dataset": "math", "sample": "2+2", "expected": "4"}
    case = (await c.post(ROOT + "/cases", headers=h, json=sample)).json()["id"]
    assert (await c.post(ROOT + "/cases", headers=h, json=sample)).status_code == 409
    answer = {"answer": "4", "duration_ms": 10, "cost_micros": 15}
    evaluation = {
        "dataset": "math",
        "baseline_id": a,
        "candidate_id": b,
        "mode": "offline",
        "min_quality": 80,
        "max_p95_ms": 11,
        "max_cost_micros": 20,
    }
    assert (await c.post(ROOT + "/evaluations", headers=h, json=evaluation)).status_code == 422
    pair = {
        "case_id": case,
        "baseline": answer,
        "candidate": {"answer": "private-answer", "cost_micros": None, "duration_ms": 12},
    }
    result = await c.post(ROOT + "/evaluations", headers=h, json=evaluation | {"pairs": [pair]})
    assert result.status_code == 200, result.text
    assert len(result.json()["report"]["reasons"]) == 3 and "private-answer" not in result.text
    gate = ROOT + "/gates/" + sha
    params = {
        "dataset": "math",
        "baseline_id": a,
        "min_quality": 100,
        "max_p95_ms": 3000,
        "max_cost_micros": 20,
    }
    assert not (await c.get(gate, headers=read, params=params)).json()["passed"]
    online = evaluation | {"mode": "gateway", "max_p95_ms": 3000}
    monkeypatch.setenv("PORTAL_LENS_GATEWAY_URL", "https://example.invalid")
    monkeypatch.setenv("PORTAL_LENS_MODELS", "alpha,beta")
    monkeypatch.setenv("PORTAL_LENS_GATEWAY_KEY", "test-budget-only")
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://example.invalid/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer test-budget-only"
        seen.append(json.loads(request.content)["messages"][0]["content"])
        return httpx.Response(
            200,
            headers={"x-litellm-response-cost": "0.000015"},
            json={"choices": [{"message": {"content": "4"}}]},
        )

    constructor = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: constructor(transport=httpx.MockTransport(respond), **kw),
    )
    result = await c.post(ROOT + "/evaluations", headers=h, json=online)
    assert result.status_code == 200, result.text
    monkeypatch.setenv("PORTAL_LENS_DAILY_CALLS", "3")
    assert (await c.post(ROOT + "/evaluations", headers=h, json=online)).status_code == 429
    assert seen == ["a 2+2", "b 2+2"]
    assert result.json()["report"]["candidate"]["cost_micros"] == 15
    assert (await c.get(gate, headers=read, params=params)).json()["passed"]
    assert not (await c.get(gate, headers=read, params=params | {"max_cost_micros": 5})).json()[
        "passed"
    ]
    await c.post(ROOT + "/cases", headers=h, json=sample | {"sample": "2*2"})
    assert not (await c.get(gate, headers=read, params=params)).json()["passed"]
    assert "test-budget-only" not in (await c.get(ROOT + "/lab", headers=read)).text
    async with sessionmaker() as session:
        values = await session.scalars(
            text("SELECT after FROM audit_log WHERE action LIKE 'lens.%'")
        )
        trail = str(list(values))
        assert all(term not in trail for term in ["private-answer", "credential", "2+2"])


async def test_lens_reviewer_does_not_invent_evidence(
    report_client: httpx.AsyncClient, idp: FakeIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = idp.headers("admin", ["platform_admin"])
    c = report_client
    body = sample()
    await c.post(OTLP, headers=h, json=body)
    monkeypatch.setattr(lens_eval, "gateway_models", lambda: ["judge"])

    async def judge(model: str, message: str) -> lens_eval.LensAnswer:
        assert model == "judge" and "private" not in message and TRACE not in message
        return lens_eval.LensAnswer(answer="[999]", duration_ms=1, cost_micros=0)

    monkeypatch.setattr(lens_eval, "invoke", judge)
    rule = {"hours": 24, "slow_ms": 10, "model": "", "reviewer": "judge"}
    assert (await c.post(ROOT + "/investigations", headers=h, json=rule)).status_code == 502
    assert not (await c.get(ROOT + "/signals", headers=h)).json()

    async def verified(model: str, message: str) -> lens_eval.LensAnswer:
        return lens_eval.LensAnswer(answer="[0]", duration_ms=1, cost_micros=0)

    monkeypatch.setattr(lens_eval, "invoke", verified)
    review = await c.post(ROOT + "/investigations", headers=h, json=rule)
    assert review.status_code == 200 and review.json()["findings"][0]["category"] == "error"


async def test_schedule_failure_recovery_and_expired_steps(
    report_client: httpx.AsyncClient,
    idp: FakeIdP,
    ch: ClickHouse,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    c = report_client
    rule = {"model": "", "hours": 1, "slow_ms": 50}
    job = (await c.post(ROOT + "/schedules", headers=admin, json=rule)).json()
    token = "b" * 32
    await ch.insert(
        "lens_span",
        [
            {
                "trace_id": token,
                "span_id": SPAN,
                "started_at": "2020-01-01 00:00:00.000",
                "operation": "chat",
                "failed": True,
            }
        ],
    )
    assert (await c.get(ROOT + "/traces/" + token, headers=admin)).status_code == 404
    unavailable = ClickHouse(
        httpx.AsyncClient(
            base_url="https://example.invalid",
            transport=httpx.MockTransport(lambda _: httpx.Response(503)),
        ),
        "unavailable",
    )
    try:
        async with sessionmaker() as session:
            assert await tick(session, unavailable)
            assert not await tick(session, ch)
    finally:
        await unavailable.aclose()
    jobs = (await c.get(ROOT + "/investigations", headers=admin)).json()
    assert jobs["schedules"][0]["last_failure"] and not jobs["investigations"]
    url = ROOT + "/schedules/" + str(job["id"])
    assert (await c.patch(url, headers=admin, params={"enabled": False})).is_success
    async with sessionmaker() as session:
        assert not await tick(session, ch)
    assert (await c.patch(url, headers=admin, params={"enabled": True})).is_success
    async with sessionmaker() as session:
        assert await tick(session, ch)
    jobs = (await c.get(ROOT + "/investigations", headers=admin)).json()
    assert not jobs["schedules"][0]["last_failure"]
    assert jobs["investigations"][0]["reviewed"] == 0
