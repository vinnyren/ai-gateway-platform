"""显式运行的隔离联测。门户走 ASGI，网关走 Docker，中文向量由本机服务推理。"""

import os
import secrets
from typing import Any
from urllib.parse import urlsplit

import httpx
from portal_fakes import FakeIdP
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_channels import _kek, _publish
from worker_billing import _org, _paid, _records, _token

from gw_contracts.billing_state import BillingState
from gw_contracts.clickhouse import ClickHouse
from gw_contracts.events import CUSTOMER_ORG_FIELD, UsageEvent
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_contracts.valkey import connect
from portal_api.main import create_app
from portal_api.settings import Settings
from portal_worker.billing_sync import BillingSync
from portal_worker.price_sync import sync_once
from portal_worker.settlement import Settler
from portal_worker.usage_sink import UsageSink


class LocalVector(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "host.docker.internal" and request.url.path == "/v1/embeddings"
        request.url = request.url.copy_with(host="127.0.0.1")
        return await super().handle_async_request(request)


async def test_native_vector_release(
    sessionmaker: async_sessionmaker[AsyncSession], idp: FakeIdP, ch: ClickHouse
) -> None:
    gateway = os.environ["LITELLM_CONTRACT_URL"]
    store = os.environ["LITELLM_CUSTOMER_CONTRACT_VALKEY_URL"]
    if os.environ.get("E2E_NATIVE_VECTOR") != "1" or any(
        urlsplit(s).hostname != "127.0.0.1" for s in [gateway, store]
    ):
        raise RuntimeError("仅允许本机隔离代理")
    admin = LiteLLMAdmin.create(gateway, os.environ["LITELLM_CONTRACT_KEY"])
    app = create_app(
        Settings(env="e2e", channel_kek=SecretStr(_kek()), valkey_url=store),
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=admin,
    )
    app.state.model_trial_transport = LocalVector()
    staff = {
        name: idp.headers(name, [role])
        for name, role in [("ops", "operations"), ("fin", "finance"), ("admin", "platform_admin")]
    }
    model = "local-vector-zh"
    name = "src-" + model + "-" + secrets.token_hex(3)
    version = "sentence-zh"
    cost = {"currency": "CNY", "input": 2000000, "output": 0}
    secret = secrets.token_hex(20)
    issued = None
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://portal"
        ) as portal,
        connect(store) as cache,
        httpx.AsyncClient(base_url=gateway, trust_env=False, timeout=12) as gw,
    ):

        async def api(path: str, data: dict[str, Any] | None = None, role: str = "admin") -> Any:
            r = await portal.request(
                "GET" if data is None else "POST", "/api/v1" + path, json=data, headers=staff[role]
            )
            assert secret not in r.text
            assert r.is_success, (path, r.status_code, r.text[:200])
            return r.json()

        try:
            await _publish(
                portal,
                staff,
                {
                    "tiers": {"standard": 1000000},
                    "models": {model: {"base_cost": cost, "ratio_ppm": 1500000}},
                    "channels": {name: {"model": model, "cost": cost}},
                },
            )
            host = f"http://host.docker.internal:{int(os.environ['E2E_VECTOR_PORT'])}/v1"
            channel = await api(
                "/channels",
                dict(
                    name=name,
                    model=model,
                    compliance_level="official",
                    provider="openai_compatible",
                    model_kind="embedding",
                    rpm=90,
                    tpm=120000,
                    timeout_seconds=20,
                    max_retries=0,
                    context_tokens=8192,
                    dimensions=640,
                    upstream_model=version,
                    base_url=host,
                    weight=1,
                    priority=1,
                ),
            )
            key = channel["id"]
            root = "/model-releases"
            conn = await api(
                root + "/connections", dict(name="向量服务", channel_id=key, secret=secret)
            )
            pool = await api(
                root + "/pools", dict(name="本机池", connection_id=conn["id"], rpm=500, tpm=500000)
            )
            await api(
                root + "/bindings",
                dict(
                    channel_id=key,
                    pool_id=pool["id"],
                    contract="本机",
                    unit="tokens",
                    rpm=90,
                    tpm=120000,
                ),
            )
            binding = next(x for x in (await api(root))["bindings"] if x["channel_id"] == key)
            assert binding["observed"] and not binding["observed"]["mismatch"], binding["observed"]
            trial = await api(
                root + "/bindings/" + key + "/trial",
                dict(revision=binding["revision"], candidate=version),
            )
            assert trial["ok"] and trial["estimated_micros"] > 0, trial
            print("trial", trial["summary"], trial["estimated_micros"])
            spec = dict(
                version="1.0",
                release_notes="中文向量",
                announcement="联测发布",
                contract_ref="LOCAL",
                price_version=(await api("/catalog/products"))["version"],
                listing=dict(
                    display_name="本地向量",
                    vendor="隔离实验室",
                    capabilities=["embedding"],
                    context_tokens=8192,
                ),
                inputs=["text"],
                outputs=["vector"],
            )
            await api(
                "/catalog/products",
                dict(model=model, revision=0, action="submit", spec=spec, note="联测上架"),
                "ops",
            )
            await api(
                "/catalog/products",
                dict(model=model, revision=1, action="approve", note="核对试跑"),
            )
            assert "本地向量" in (await portal.get("/api/v1/marketplace")).text
            engine = sessionmaker.kw["bind"]
            org = await _org(engine, paid=1000000)
            token = await _token(engine, org)
            team = "org-" + org
            metadata = {"kind": "customer", CUSTOMER_ORG_FIELD: org}
            await admin.ensure_team(team, team, models=["gw-public"], metadata=metadata)
            await sync_once(engine, cache)
            await BillingSync(engine, cache, None).resync_all()
            issued = await admin.generate_key(
                "access-" + name,
                team,
                models=[],
                metadata=metadata | {"token_id": token},
                expires_in_s=120,
            )
            await cache.xgroup_create("usage_events", name, id="$", mkstream=True)
            sink = UsageSink(
                cache,
                ch,
                group=name,
                block_ms=8000,
                consumer="live",
                settler=Settler(sessionmaker.kw["bind"], cache),
            )
            headers = {"Authorization": "Bearer " + issued.plaintext}
            rejected = await gw.post(
                "/v1/embeddings",
                headers=headers,
                json={"model": model, "input": ["错误维度"], "dimensions": 128},
            )
            assert rejected.status_code == 400
            r = await gw.post(
                "/v1/embeddings",
                headers={"Authorization": "Bearer " + issued.plaintext},
                json={
                    "model": model,
                    "input": ["如何重置密码", "怎样重置密码"],
                    "dimensions": 640,
                    "encoding_format": "float",
                },
            )
            assert r.status_code == 200, (r.status_code, r.json().get("error", {}).get("code"))
            vectors = [x["embedding"] for x in r.json()["data"]]
            assert [len(x) for x in vectors] == [640, 640] and vectors[0] != vectors[1]
            assert await sink.poll_once() == 1
            assert not await sink.drain_own_pending()
            (row,) = await ch.query(
                "SELECT input_tokens,bill_micros,cost_micros,price_version,channel_id "
                "FROM usage_event "
                "WHERE model={model:String}",
                {"model": model},
            )
            assert int(row["cost_micros"]) == 4 and int(row["input_tokens"]) == 2
            assert row["channel_id"] == name and int(row["price_version"]) == 1
            assert row["bill_micros"] == trial["estimated_micros"] == 6
            rows = await cache.xrevrange("usage_events", count=1)
            assert rows and rows[0][1]
            raw = rows[0][1]
            event = UsageEvent.model_validate_json(raw.get(b"event") or raw["event"])
            assert event.principal_id == org and event.hold_id and event.token_id == token
            await Settler(engine, cache).settle(event)
            (record,) = await _records(engine, org)
            assert record.ledger_txn_id and record.bill_micros == 6
            account = await BillingState(cache).account(org)
            assert account and account["paid"] == await _paid(engine, org) == 999994
            assert not await BillingState(cache).hold(event.hold_id)
            print("catalog -> embeddings -> usage_events -> ledger -> ClickHouse", row)
            await api(
                "/catalog/products",
                dict(
                    model=model,
                    revision=2,
                    action="retire",
                    spec=spec | {"migration": "迁移到独立渠道"},
                    note="实验结束",
                ),
            )
            assert "本地向量" not in (await portal.get("/api/v1/marketplace")).text
        finally:
            await cache.xgroup_destroy("usage_events", name)
            if issued:
                await admin.delete_keys([issued.key_hash])
            if await admin.deployment(name):
                await admin.delete_deployment(name)
            await admin.aclose()
