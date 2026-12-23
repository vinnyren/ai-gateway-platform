"""真实 Valkey 验证跨层竞争、拒绝不扣费、跨周期结算与可信地区。"""

import asyncio
import os
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import redis.asyncio as redis
from litellm.proxy._types import ProxyException

from gateway_ext import project_budget, source_ip
from gw_contracts.admission import AdmissionLimits
from gw_contracts.governance import Ceiling


def test_period_and_networks() -> None:
    start = datetime(2026, 12, 31, 15, 59, tzinfo=UTC)
    end = datetime(2026, 12, 31, 16, tzinfo=UTC)
    cap = Ceiling(level="organization", period="month", micros=1)
    assert cap.key(start) != cap.key(end)
    with pytest.raises(ValueError):
        AdmissionLimits.model_validate(
            {
                "networks": [
                    {"code": "BJ", "cidr": "192.0.2.0/24"},
                    {"code": "SH", "cidr": "192.0.2.0/25"},
                ]
            }
        )
    with pytest.raises(ValueError):
        AdmissionLimits.model_validate({"ceilings": [cap, cap]})
    with pytest.raises(ValueError):
        Ceiling(level="key", period="day", micros=1)


async def test_reservations_and_access(monkeypatch: pytest.MonkeyPatch) -> None:
    if not os.getenv("WORKER_TEST_VALKEY_URL"):
        pytest.skip("需 Valkey")
    async with redis.from_url(os.environ["WORKER_TEST_VALKEY_URL"]) as cache:
        monkeypatch.setattr(project_budget, "_shared_client", lambda: cache)
        monkeypatch.setattr(source_ip, "_shared_client", lambda: cache)
        token, dept, project = [str(uuid.uuid4()) for _ in range(3)]
        auth = SimpleNamespace(
            metadata={
                "token_id": token,
                "kind": "internal",
                "department_id": dept,
                "project_id": project,
                "portal_policy": {"access": {"regions": ["BJ"]}},
            }
        )
        limits = AdmissionLimits.model_validate(
            {
                "networks": [{"code": "BJ", "cidr": "192.0.2.0/24"}],
                "ceilings": [
                    {
                        "level": kind,
                        "subject": uid,
                        "period": "month",
                        "micros": 100000 if kind != "key" else 150,
                    }
                    for kind, uid in [
                        ("organization", None),
                        ("team", dept),
                        ("project", project),
                        ("key", token),
                    ]
                ],
            }
        )
        packet = {"metadata": {"requester_ip_address": "192.0.2.2"}}
        await source_ip.authorize(auth, packet, "acompletion", limits)
        assert await cache.zscore("gw:region:" + token, "BJ")
        with pytest.raises(ProxyException):
            await source_ip.authorize(
                auth,
                {"metadata": {"requester_ip_address": "192.0.3.2", "region": "BJ"}},
                "acompletion",
                limits,
            )
        dep = {
            "model_info": {"id": "d", "gw_model_kind": "small_chat"},
            "litellm_params": {"input_cost_per_token": 1e-6, "output_cost_per_token": 1e-6},
        }
        router = SimpleNamespace(registry=lambda: SimpleNamespace(deployments=lambda **kw: [dep]))

        async def reserve() -> Any:
            p = project_budget.ProjectBudget.begin(
                auth,
                router,
                {"model": "m", "max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
                limits,
                False,
            )
            assert p
            await p.reserve(dep)
            return p

        now = datetime.now(UTC)
        keys = [x.key(now) for x in limits.ceilings]
        before = int(await cache.hget(keys[0], "spent") or 0)
        attempts = await asyncio.gather(*(reserve() for i in range(8)), return_exceptions=True)
        passed = [a for a in attempts if not isinstance(a, BaseException)]
        assert len(passed) == 1
        assert all(
            isinstance(a, ProxyException) and a.code == "402"
            for a in attempts
            if isinstance(a, Exception)
        )
        response = SimpleNamespace(usage={"prompt_tokens": 3, "completion_tokens": 2})
        await asyncio.gather(passed[0].settle(response), passed[0].settle(response))
        assert [int(await cache.hget(k, "spent") or 0) for k in keys] == [before + 5, 5, 5, 5]
        assert all([await cache.ttl(k) > 0 for k in keys])
        await cache.hincrby(keys[0], "spent", -5)


async def test_budget_flow_shared_accounting(monkeypatch: pytest.MonkeyPatch) -> None:
    if not os.getenv("WORKER_TEST_VALKEY_URL"):
        pytest.skip("需 Valkey")
    async with redis.from_url(os.environ["WORKER_TEST_VALKEY_URL"], decode_responses=True) as cache:
        monkeypatch.setattr(project_budget, "_shared_client", lambda: cache)
        team, token = uuid.uuid4(), uuid.uuid4()
        stream = f"test:budget:{team}"
        monkeypatch.setattr(project_budget, "TEAM_SIGNALS", stream)
        dep = {"model_info": {"id": "m"}}
        price = {"m": {"input_cost_per_token": 1, "output_cost_per_token": 1}}

        def node(amount: int = 100) -> project_budget.ProjectBudget:
            cap = Ceiling(level="team", subject=team, period="month", micros=amount * 1000000)
            return project_budget.ProjectBudget(
                "", 0, 0, 1, price, (cap,), team_id=str(team), token_id=str(token)
            )

        async def charge(cost: int) -> None:
            p = node()
            p.outputs = cost
            await p.reserve(dep)
            response = SimpleNamespace(usage={"prompt_tokens": 0, "completion_tokens": cost})
            await p.settle(response)
            await p.settle(response)

        for spend, level in [(69, 0), (1, 1), (15, 2), (10, 3)]:
            await charge(spend)
            assert await cache.xlen(stream) == level
        slow = node()
        slow.outputs = 5
        await slow.reserve(dep)
        with pytest.raises(ProxyException) as err:
            await node().reserve(dep)
        assert "project_budget_exceeded" in str(err.value.type) or str(err.value.code) == "402"
        await slow.settle(SimpleNamespace(usage={"prompt_tokens": 0, "completion_tokens": 5}))
        assert await node().remaining() == 0
        first = node()
        await first.transition("chat", "low", "r", 0, 42)
        await node().transition("chat", "low", "r2", 0, 42)
        raised = node(200)
        assert await raised.remaining() == 50
        await raised.reserve(dep)
        await raised.transition("chat", "high", "r3", 50, None)
        data = [row for _, row in (await cache.xrange(stream) or []) if row]
        assert [x["percent"] for x in data[:3]] == ["70", "85", "95"]
        assert [x["kind"] for x in data[3:]] == ["downgraded", "restored"]
        assert data[-1]["request"] == "r3"
        await cache.delete(stream, *[k for k, _, _ in raised.buckets(datetime.now(UTC))])
