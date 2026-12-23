"""分级风控、值班收敛、渠道预案与隔离边界。"""

import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from portal_fakes import FakeIdP, FakeLiteLLM
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_channels import _client, _kek, _official
from test_notifications_api import _activate, _signup
from test_run_center import seed

from gw_contracts import valkey
from gw_domain.plans import BILLING_TZ
from portal_api import channels, supply_guard
from portal_api.models import (
    ApiToken,
    CustomerBudgetVersion,
    Member,
    TokenStatus,
    UsageRecord,
)
from portal_api.settings import Settings

Sessions = async_sessionmaker[AsyncSession]
DUTY = "/api/v1/operations/duty"
NOW = datetime.now(UTC)


async def test_on_call_routing_mute_dedup_and_permissions(
    sessionmaker: Sessions, client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    auditor = idp.headers("auditor", ["auditor"])
    shift = {
        "primary_name": "值班甲",
        "backup_name": "备班乙",
        "starts_at": (NOW - timedelta(hours=1)).isoformat(),
        "ends_at": (NOW + timedelta(hours=1)).isoformat(),
        "note": "夜班",
        "media": ["IM", "电话"],
    }
    assert (await client.post(DUTY + "/shifts", headers=auditor, json=shift)).status_code == 403
    assert (await client.post(DUTY + "/shifts", headers=admin, json=shift)).status_code == 200
    assert (await client.post(DUTY + "/shifts", headers=admin, json=shift)).status_code == 409
    await seed(sessionmaker)
    path = "/api/v1/operations/incidents"
    incident = (await client.get(path, headers=admin)).json()[0]
    path += "/" + str(incident["id"])
    mute = {"version": 1, "action": "mute", "value": 30, "note": "待修复"}
    assert (await client.post(path, headers=admin, json=mute)).status_code == 200
    for _ in range(5):
        await seed(sessionmaker)

    async def receipts() -> list[str]:
        return [r["level"] for r in (await client.get(DUTY, headers=auditor)).json()["receipts"]]

    assert await receipts() == ["P2", "P2"]
    cancel = mute | {"version": 7, "action": "resume"}
    assert (await client.post(path, headers=admin, json=cancel)).status_code == 200
    await seed(sessionmaker)
    assert await receipts() == ["P1"] * 4 + ["P2"] * 2
    await seed(sessionmaker, code=0)
    assert await receipts() == ["P3"] * 2 + ["P1"] * 4 + ["P2"] * 2


async def test_risk_bands_key_region_dedup_and_visibility(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: Sessions
) -> None:
    org = await _signup(client, idp, "sample")
    await _activate(sessionmaker, org)
    path = f"/api/v1/customer-orgs/{org}"
    owner = idp.customer_headers("sample")
    other = idp.customer_headers("other")
    member = idp.customer_headers("child")
    await _signup(client, idp, "other")
    response = await client.post(
        path + "/members",
        headers=owner,
        json={"idp_subject": "child", "display_name": "成员", "role": "org_member"},
    )
    assert response.status_code == 201
    base = path + "/risk-alerts"
    for actor in (other, member):
        assert (await client.get(base, headers=actor)).status_code == 403
    assert (await client.put(base, headers=owner, json={"warning": 86})).status_code == 422
    settings = {"burst": 3, "media": ["Webhook", "短信"]}
    assert (await client.put(base, headers=owner, json=settings)).status_code == 200
    assert (await client.put(base, headers=owner, json=settings)).status_code == 409
    key = uuid4()
    amount = 100_000_000
    async with sessionmaker.begin() as session:
        owner_id = await session.scalar(select(Member.id).where(Member.idp_subject == "sample"))
        session.add(
            ApiToken(
                id=key,
                alias="不应泄露",
                customer_org_id=UUID(org),
                member_id=owner_id,
                status=TokenStatus.ACTIVE,
                limit_daily_micros=amount,
            )
        )
        session.add(
            CustomerBudgetVersion(
                customer_org_id=UUID(org),
                subject_id=UUID(org),
                version=1,
                period="monthly",
                cap_micros=amount,
                webhook=True,
                effective_at=NOW,
                operation_id=uuid4(),
            )
        )
    for index, (increment, level) in enumerate(((70, "P3"), (15, "P2"), (10, "P1"), (5, "P1"))):
        async with sessionmaker.begin() as session:
            session.add(
                UsageRecord(
                    settle_key=str(index),
                    call_id=str(index),
                    customer_org_id=UUID(org),
                    token_id=str(key),
                    model="demo",
                    channel_id="trial",
                    usage={},
                    usage_source="real",
                    succeeded=True,
                    price_tier="standard",
                    occurred_at=NOW,
                    bill_micros=increment * 1000000,
                    spend_day=NOW.astimezone(BILLING_TZ).date(),
                )
            )
        n = (await client.post(base + "/scan", headers=owner)).json()
        assert n == (3 if index == 2 else 2)
        assert (await client.post(base + "/scan", headers=owner)).json() == 0
        board = (await client.get(base, headers=owner)).json()
        assert board["receipts"][0]["title"].startswith(level)
        assert "Webhook" in board["receipts"][0]["local_media"]
        assert board["receipts"][0]["email"] == "pending"
    assert "不应泄露" not in (await client.get(path + "/notifications", headers=member)).text
    activity = path + f"/tokens/{key}/activity"
    assert (await client.get(activity, headers=member)).status_code == 404
    hours = (await client.get(activity, headers=owner)).json()
    assert len(hours) == 24 and sum(h["calls"] for h in hours) == 4


async def test_monitor_recovery_then_failed_live_traffic() -> None:
    state = supply_guard.GuardStatus.model_validate({"automatic": True, "fail_limit": 2})
    assert supply_guard.observe(state, NOW, True, [(1, False), (2, False)])
    assert str(state.state) == "open"
    assert not supply_guard.observe(state, NOW, True, [])
    assert supply_guard.observe(state, NOW, True, [])
    assert str(state.state) == "observing"
    assert supply_guard.observe(state, NOW, True, [(3, False), (4, False)])
    assert str(state.state) == "held"
    assert not supply_guard.observe(state, NOW, True, [])


async def test_channel_order_expiry_and_formal_only_guard(
    sessionmaker: Sessions, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    ops = idp.headers("ops", ["operations"])
    settings = Settings(channel_kek=SecretStr(_kek()))
    async with _client(settings, sessionmaker, idp, litellm) as client:
        created = await client.post("/api/v1/channels", headers=admin, json=_official())
        key = UUID(created.json()["id"])
        base = f"/api/v1/channels/{key}/guard"
        edit = {
            "verify_hold": True,
            "revision": 0,
            "note": "启用预案",
            "contract_end": (NOW + timedelta(days=1)).isoformat(),
        }
        assert (await client.put(base, headers=ops, json=edit)).status_code == 403
        assert (await client.put(base, headers=admin, json=edit)).status_code == 200
        assert (await client.put(base, headers=admin, json=edit)).status_code == 409
        async with sessionmaker.begin() as s:
            assert not await supply_guard.verification(s, key, 1, True)
            assert (await supply_guard.current(s, key)).state == "normal"
            assert await supply_guard.verification(s, key, 2, False)
        reason = await channels.project(sessionmaker, litellm.admin(), None, key)
        assert reason and "已摘除" in reason
        assert "ds-official" not in litellm.deployments
        board = (await client.get(base, headers=admin)).json()
        assert board["status"]["state"] == "held"
        assert {r["category"] for r in board["orders"]} == {
            "折扣合同即将到期",
            "演练抽检",
            "验真复核",
        }
        assert (
            await client.post(
                base + "/resume", headers=admin, json={"revision": 2, "note": "尚未复测"}
            )
        ).status_code == 409


async def test_shared_recovery_and_gateway_region_change() -> None:
    from portal_api import risk_alerts

    url = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not url:
        import pytest

        pytest.skip("未配置隔离测试 Valkey")
    token = uuid4()
    region = "gw:region:" + str(token)
    circuit = "gw:route:circuit:" + str(token)
    async with valkey.connect(url) as cache:
        try:
            t = int(NOW.timestamp())
            await cache.hset(circuit, mapping={"recovered": t - 7, "opened": t, "until": t + 1})
            assert await supply_guard.circuits(url, [str(token)]) == {str(token): t}
            await cache.hset(circuit, mapping={"until": 0})
            assert not await supply_guard.circuits(url, [str(token)])
            await cache.hset(circuit, mapping={"recovered": t + 2, "relapsed": t})
            assert await supply_guard.circuits(url, [str(token)]) == {str(token): t}
            await cache.zadd(region, {"CN": t, "Other": t - 3601, "SG": t - 59})
            settings = Settings(gateway_valkey_url=url)
            assert (await risk_alerts._regions(settings, [token], NOW)) == {token: 2}
        finally:
            await cache.delete(region, circuit)


async def test_manual_circuit_order_immediate_idempotent_and_authorized(
    sessionmaker: Sessions, idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    import asyncio

    import pytest

    from gw_contracts.governance import CIRCUIT_HOLDS
    from portal_api import circuit_orders

    url = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not url:
        pytest.skip("未配置隔离 Valkey")
    name = "isolated-" + uuid4().hex[:12]
    circuit = "gw:route:circuit:" + name
    admin = idp.headers("admin", ["platform_admin"])
    auditor = idp.headers("auditor", ["auditor"])
    settings = Settings(channel_kek=SecretStr(_kek()))
    async with (
        _client(settings, sessionmaker, idp, litellm) as client,
        valkey.connect(url, decode_responses=True) as cache,
    ):
        created = await client.post("/api/v1/channels", headers=admin, json=_official(name=name))
        base = "/api/v1/channels/" + created.json()["id"] + "/guard"
        shift = {
            "primary_name": "主值",
            "backup_name": "备值",
            "starts_at": (NOW - timedelta(hours=1)).isoformat(),
            "ends_at": (NOW + timedelta(hours=1)).isoformat(),
            "note": "回归",
            "media": ["IM"],
        }
        assert (await client.post(DUTY + "/shifts", headers=admin, json=shift)).status_code == 200
        event = str(int(NOW.timestamp()))
        try:
            await cache.hset(circuit, mapping={"manual": event, "until": "1"})
            await cache.hset(CIRCUIT_HOLDS, name, event)
            await asyncio.gather(*(circuit_orders.deliver(sessionmaker, url) for _ in range(3)))
            [order] = (await client.get(base, headers=admin)).json()["orders"]
            assert order["severity"] == "P1" and order["evidence"] == "circuit:" + event
            receipts = (await client.get(DUTY, headers=auditor)).json()["receipts"]
            assert [r["level"] for r in receipts] == ["P1", "P1"]
            resolution = f"{base}/orders/{order['id']}/resolve"
            body = {"note": "恢复后只允许单路探测", "revision": 0}
            assert (await client.post(resolution, headers=auditor, json=body)).status_code == 403
            await circuit_orders.deliver(sessionmaker, url)
            assert await cache.hget(circuit, "manual") == event
            assert (await client.post(resolution, headers=admin, json=body)).status_code == 200
            assert (await client.post(resolution, headers=admin, json=body)).status_code == 409
            await circuit_orders.deliver(sessionmaker, url)
            assert not await cache.hexists(circuit, "manual")
            assert not await cache.hexists(CIRCUIT_HOLDS, name)
            assert await cache.hget(circuit, "retry") == "1"
            newer = str(int(event) + 1)
            await cache.hset(circuit, "manual", newer)
            await cache.hset(CIRCUIT_HOLDS, name, newer)
            await cache.eval(circuit_orders._RELEASE, 2, CIRCUIT_HOLDS, circuit, name, event)
            assert await cache.hget(circuit, "manual") == newer
            await circuit_orders.deliver(sessionmaker, url)
            assert len((await client.get(base, headers=admin)).json()["orders"]) == 2
        finally:
            await cache.hdel(CIRCUIT_HOLDS, name)
            await cache.delete(circuit)


async def test_budget_retry_after_lost_ack_has_one_notice(
    sessionmaker: Sessions, client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    import asyncio
    from unittest.mock import AsyncMock, patch

    import pytest
    from test_api import _setup_dept

    from portal_api import team_alerts

    url = os.environ.get("WORKER_TEST_VALKEY_URL")
    if not url:
        pytest.skip("未配置隔离 Valkey")
    team, _, _ = await _setup_dept(client, idp)
    stream = "isolated-budget-" + uuid4().hex
    stop = asyncio.Event()
    async with valkey.connect(url, decode_responses=True) as cache:
        await cache.xadd(
            stream, {"team": team, "kind": "threshold", "percent": 70, "spent": 70, "limit": 100}
        )
        delete_event = cache.xdel
        acknowledgments = 0

        async def acknowledge(key: str, item: str) -> None:
            nonlocal acknowledgments
            acknowledgments += 1
            if acknowledgments == 1:
                raise TimeoutError("数据库已提交，本轮未能确认消费")
            await delete_event(key, item)
            stop.set()

        try:
            with (
                patch.object(team_alerts, "TEAM_SIGNALS", stream),
                patch.object(type(cache), "xdel", AsyncMock(side_effect=acknowledge)),
            ):
                async with asyncio.timeout(5):
                    await team_alerts.consume(sessionmaker, url, stop)
                assert acknowledgments == 2
                assert await cache.xlen(stream) == 0
                async with sessionmaker() as db:
                    [notice] = await team_alerts.recent(db, UUID(team))
                    assert (notice.kind, notice.percent, notice.spent) == ("threshold", 70, 70)
                resp = await client.get(DUTY, headers=idp.headers("review", ["auditor"]))
                [receipt] = [
                    item for item in resp.json()["receipts"] if item["source"] == "team_budget"
                ]
                assert receipt["level"] == "P3"
                assert receipt["label"] == "团队预算"
                assert receipt["summary"] == f"团队预算已达 70% · 审计 #{notice.id}"
        finally:
            await cache.delete(stream)
