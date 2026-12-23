"""回环 HTTPS 接收端。供应商数据和模型样本均为合成数据，不接触生产服务。"""

import asyncio
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from delivery_inbox import tls_pair
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_probes import ROOT, _create, _sample

from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.plans import BILLING_TZ
from portal_api import audit, channels, supplier
from portal_api.models import Channel
from portal_api.probe_schedule import schedule
from portal_api.probes import collector
from portal_api.settings import Settings


async def test_tls_collectors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    ca = tmp_path / "ca.pem"
    context, _ = tls_pair(tmp_path, ca)
    headers = idp.headers("admin", ["platform_admin"])
    name = "inspected-" + uuid4().hex[:12]
    target = await _create(client, headers, name)
    key = UUID(target)
    direct = await _create(client, headers, "direct", provider="deepseek")
    small = await _create(client, headers, "small", version="small-v1")
    path = f"{ROOT}/{target}"
    evidence = {
        "baseline": _sample(direct).model_dump(mode="json"),
        "positive": _sample(direct).model_dump(mode="json"),
        "negative": _sample(small, "degraded", "small-v1").model_dump(mode="json"),
    }
    result = await client.post(
        path + "/profiles",
        headers=headers,
        json={"revision": 0, "note": "隔离样本", "evidence": evidence},
    )
    assert result.status_code == 201, result.text
    jobs: list[tuple[str, int]] = []
    quote = {
        "balance_micros": 50000,
        "allowance": 200,
        "remaining": 0,
        "input_micros": 1200000,
        "output_micros": 3500000,
    }

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode().splitlines()
            method, route, _ = head[0].split()
            mime = "application/json"
            if route == "/metrics":
                mime = "text/plain; version=0.0.4"
                body = (
                    b'vllm:num_requests_running{model_name="model-v1"} 4\n'
                    b'vllm:num_requests_running{model_name="other"} 17\n'
                    b'vllm:num_requests_waiting{model_name="model-v1"} 12\n'
                )
            elif route == "/quote":
                body = json.dumps(quote).encode()
            else:
                assert method == "POST" and route == "/sample"
                length = next(
                    int(h.split(":")[1]) for h in head if h.lower().startswith("content-length:")
                )
                task = json.loads(await reader.readexactly(length))
                assert all(set(x) == {"key", "prompt"} for x in task["items"])
                requested = {q["key"] for q in task["items"]}
                jobs.append((task["scope"], len(requested)))
                trace = _sample(target, "mismatch" if len(jobs) == 4 else "normal")
                trace.samples = [s for s in trace.samples if s.key in requested]
                if len(jobs) == 1:
                    trace.samples.pop()
                body = trace.model_dump_json().encode()
            writer.write(
                (
                    f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n"
                    f"Content-Type: {mime}\r\nConnection: close\r\n\r\n"
                ).encode()
                + body
            )
            await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context) as listener:
        root = f"https://127.0.0.1:{listener.sockets[0].getsockname()[1]}"
        settings = Settings(
            env="prod",
            adapter_ca_file=str(ca),
            supplier_sources={name: root + "/metrics"},
            probe_collectors={name: root + "/sample"},
        )
        with pytest.raises(httpx.ConnectError):
            await supplier.fetch(root + "/metrics")
        async with sessionmaker.begin() as db:
            channel = await db.get(Channel, key)
            assert channel is not None
            data = await supplier.load(db, key)
            data.policy.adaptive = True
            await supplier.sync(db, channel, data, settings)
            assert data.sample and (data.sample.concurrent, data.sample.queued) == (4, 12)
            assert data.adjustment.factor == 50
            settings.supplier_sources[name] = root + "/quote"
            await supplier.sync(db, channel, data, settings)
            assert (
                data.adjustment.factor == 0 and data.sample.model_dump(exclude_none=True) == quote
            )
            last = data.synchronized_at
            quote["remaining"] = 201
            await supplier.sync(db, channel, data, settings)
            assert data.error and data.synchronized_at == last
        async with sessionmaker() as db:
            saved = await supplier.load(db, key)
            assert (
                saved.sample
                and saved.sample.remaining == 0
                and saved.sample.input_micros == 1200000
            )
        start = datetime.now(BILLING_TZ).replace(day=1)
        monday = start + timedelta(days=(7 - start.weekday()) % 7)
        assert await schedule(sessionmaker, monday, settings) == 1
        state = (await client.get(path, headers=headers)).json()
        (job,) = state["awaiting"]
        assert await schedule(sessionmaker, monday, settings) == 0
        actor = audit.Actor("system:probe", "system")
        assert await collector.dispatch(sessionmaker, settings, key, job, actor)
        assert not await collector.dispatch(sessionmaker, settings, key, job, actor)
        assert await schedule(sessionmaker, monday + timedelta(days=1), settings) == 0
        state = (await client.get(path, headers=headers)).json()
        assert jobs == [("full", 530), ("full", 530), ("daily", 70)]
        assert not state["awaiting"] and state["admission"] == "eligible"
        assert [e["measurement"]["attempted"] for e in state["history"] if e["kind"] == "run"] == [
            70,
            530,
        ]

        quote["remaining"] = 200
        async with sessionmaker.begin() as db:
            channel = await db.get(Channel, key)
            assert channel is not None
            data = await supplier.load(db, key)
            await supplier.sync(db, channel, data, settings)
            assert data.adjustment.factor > 0
        guard = f"/api/v1/channels/{key}/guard"
        enable = await client.put(
            guard, headers=headers, json={"revision": 0, "verify_hold": True, "note": "抽检摘除"}
        )
        assert enable.status_code == 200, enable.text
        # 可选的专用回环网关只接收本次随机部署，不向外部厂商发送题目。
        endpoint = os.getenv("TEST_PROBE_LITELLM_URL")
        faulted = litellm.admin()
        admin = faulted
        if endpoint:
            if not re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d{4}", endpoint):
                raise ValueError("仅允许本机隔离端口")
            admin = LiteLLMAdmin.create(endpoint, os.environ["LITELLM_CONTRACT_KEY"])
        try:
            if endpoint:
                transport: Any = client._transport
                monkeypatch.setattr(transport.app.state, "litellm", admin)
                assert await channels.project(sessionmaker, admin, None, key) is None
            assert await admin.deployment(name) is not None
            # 指纹不符后，模拟首次下发失败。重跑只重试摘除，不能重复抽样或建单。
            due = monday + timedelta(days=2)
            litellm.fail_next["/model/delete"] = 503
            assert await schedule(sessionmaker, due, settings, admin=faulted) == 1
            board = (await client.get(path, headers=headers)).json()
            assert board["admission"] == "hold"
            assert await admin.deployment(name) is not None
            assert await schedule(sessionmaker, due, settings, admin=admin) == 0
            assert await admin.deployment(name) is None
            assert len(jobs) == 4
            detail = (await client.get(guard, headers=headers)).json()
            assert detail["status"]["state"] == "held"
            assert [o["severity"] for o in detail["orders"] if o["category"] == "验真复核"] == [
                "P1"
            ]
            resume = {"revision": detail["status"]["revision"], "note": "人工复验"}
            assert (
                await client.post(guard + "/resume", headers=headers, json=resume)
            ).status_code == 409
            [pending] = board["pending"]
            review = await client.post(
                path + "/reviews",
                headers=headers,
                json={"revision": board["revision"], "note": "已定位指纹差异", "run_id": pending},
            )
            assert review.status_code == 201
            retest = await client.post(
                path + "/runs",
                headers=headers,
                json={
                    "revision": review.json(),
                    "note": "整改后完整复测",
                    "retest_of": pending,
                    "evidence": _sample(target).model_dump(mode="json"),
                },
            )
            assert retest.status_code == 201, retest.text
            assert await admin.deployment(name) is None
            recovered = await client.post(guard + "/resume", headers=headers, json=resume)
            assert recovered.status_code == 200, recovered.text
            assert await admin.deployment(name) is not None
        finally:
            await faulted.aclose()
            if endpoint:
                try:
                    await admin.delete_deployment(name)
                finally:
                    await admin.aclose()
