"""Full platform integration with a deterministic supplier at the last hop only."""

import asyncio
import base64
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_price_book_api import _content, _publish

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.valkey import connect
from portal_api import personal
from portal_api.main import create_app
from portal_api.models import ApiToken, StaffAccount, StaffRole, StaffRoleMember
from portal_api.personal import ledger
from portal_api.settings import Settings
from portal_worker.settlement import Settler
from portal_worker.trace_sink import TraceSink
from portal_worker.usage_sink import UsageSink

BASE = "http://localhost:8890"
URL = "/api/v1/personal-plans"


@asynccontextmanager
async def workers(
    settings: Settings, ch: ClickHouse, sm: async_sessionmaker[AsyncSession], mp: pytest.MonkeyPatch
) -> AsyncIterator[None]:
    async with connect(settings.valkey_url) as vk:
        use = "test-usage-" + uuid.uuid4().hex
        trace = "test-request-" + uuid.uuid4().hex
        mp.setattr(ledger, "USAGE_STREAM", use)
        mp.setattr(ledger, "TRACE_STREAM", trace)
        engine = sm.kw["bind"]
        sink = UsageSink(
            vk, ch, settler=Settler(engine, vk), stream=use, group="test", consumer="a", block_ms=50
        )
        traces = TraceSink(
            vk, ch, engine=engine, stream=trace, group="test", consumer="a", block_ms=50
        )
        stop = asyncio.Event()
        tasks = [asyncio.create_task(sink.run(stop)), asyncio.create_task(traces.run(stop))]
        try:
            yield
        finally:
            stop.set()
            await asyncio.gather(*tasks)
            await vk.delete(use, trace)


async def test_real_registry_to_settlement(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    ch: ClickHouse,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = tmp_path / "opencode"
    cli.touch()
    endpoint = "https://provider.example/plan/v1"
    settings = Settings(
        personal_origin=BASE,
        personal_opencode=str(cli),
        channel_kek=SecretStr("k1:" + base64.b64encode(os.urandom(32)).decode()),
        env="e2e",
        valkey_url=os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15"),
    )
    app = create_app(
        settings,
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
        clickhouse=ch,
    )

    class Users:
        def headers(self, realm: str, user: str) -> dict[str, str]:
            return idp.headers(
                user, [{"admin": "platform_admin", "ops": "operations", "finance": "finance"}[user]]
            )

    users = Users()
    owner = users.headers("staff", "admin")
    finance = users.headers("staff", "finance")
    ops = users.headers("staff", "ops")
    calls = []

    def execute(_: Path, key: str, prompt: str, row: dict[str, Any]) -> str:
        with ledger.span(row, "supplier", "client"):
            calls.append(row["model"])
            row.update(
                verified=True,
                http=200,
                finish="stop",
                tokens=dict(input_tokens=2, output_tokens=1),
                prompt=2,
                completion=1,
                first=1,
            )
        return "reply-only"

    monkeypatch.setattr(personal, "execute", execute)
    async with (
        workers(settings, ch, sessionmaker, monkeypatch),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http,
    ):
        await _publish(http, ops, finance, _content())
        http.headers.update(owner)

        async def cfg() -> dict[str, Any]:
            r = await http.get(URL)
            assert r.status_code == 200
            return dict(r.json()["config"])

        account = (await http.get("/api/v1/me")).json()
        assert (await http.get(URL)).status_code == 403
        mgr = idp.headers("granter", ["platform_admin"])
        await http.get("/api/v1/me", headers=mgr)
        accs = (await http.get("/api/v1/staff/accounts?q=admin", headers=mgr)).json()["items"]
        member = next(x for x in accs if x["idp_subject"] == account["subject"])
        role_res = await http.post(
            "/api/v1/staff/roles",
            headers=mgr,
            json=dict(
                code="personal_plans",
                name="编程",
                permissions=["personal_plan:" + k for k in ["manage", "invoke", "read"]],
                data_scope="all",
            ),
        )
        assert role_res.status_code == 201, role_res.text
        grant = await http.post(
            "/api/v1/staff/roles/" + role_res.json()["id"] + "/members",
            headers=mgr,
            json={"account_ids": [member["id"]]},
        )
        assert grant.is_success
        empty = await cfg()
        assert not any(empty[k] for k in ("channels", "models", "routes", "connections"))
        dept = (await http.post("/api/v1/departments", json=dict(name="试用团队"))).json()["id"]
        prefix = "/api/v1/departments/" + dept
        opened = await http.put(
            prefix + "/experiment-access", json=dict(enabled=True, note="开启测试")
        )
        assert opened.status_code == 200
        employee = await http.post(
            prefix + "/employees", json=dict(idp_subject=account["subject"], display_name="持有人")
        )
        assert employee.status_code == 201, employee.text
        project = (await http.post(prefix + "/projects", json=dict(name="编辑器"))).json()["id"]
        http.headers["Origin"] = BASE
        url_conn = "/api/v1/model-releases/connections"
        res = await http.post(
            url_conn,
            json=dict(name="WORK", personal_endpoint="http://127.0.0.1", secret="unused"),
        )
        assert res.status_code == 422 and "unused" not in res.text
        connection = await http.post(
            url_conn, json=dict(name="WORK", personal_endpoint=endpoint, secret="unused")
        )
        assert connection.status_code == 201 and "unused" not in connection.text, connection.text
        content = _content()
        for alias in ["fifth", "sixth"]:
            model = "exp/" + alias
            name = "supply-" + alias
            req = dict(
                personal_connection_id=connection.json()["id"],
                name=name,
                model=model,
                upstream_model="custom-" + alias,
                provider="openai_compatible",
                base_url=endpoint,
                compliance_level="internal_experiment",
                rpm=5,
                max_retries=0,
                timeout_seconds=60,
            )
            register = await http.post(
                "/api/v1/channels",
                json=req,
                headers={"X-Config-Revision": str((await cfg())["revision"])},
            )
            assert register.status_code == 201, register.text
            assert name not in litellm.deployments
            content.setdefault("channels", {})[name] = dict(
                model=model, cost=dict(currency="CNY", input=1000000, output=3000000)
            )
        assert not (await cfg())["models"]["fifth"]["priced"]
        await _publish(http, ops, finance, content)
        bound = await http.put(
            URL + "/scope",
            json=dict(project_id=project, name="真实部门令牌", models=["exp/fifth", "exp/sixth"]),
        )
        assert bound.status_code == 200, bound.text
        async with sessionmaker() as db:
            identity = await personal.identity_for(db, account["subject"])
        del http.headers["Origin"]
        c = await cfg()
        assert not c["models"]["fifth"]["available"]
        assert (await http.get(URL, headers={"Host": "other.test"})).status_code == 403

        def cmd(revision: int, target: str = "fifth", action: str = "test") -> dict[str, Any]:
            return dict(
                id=uuid.uuid4().hex,
                revision=revision,
                action=action,
                target=target,
                prompt="question-only",
            )

        initial = cmd(c["revision"])
        assert (await http.post(URL + "/run", json=initial)).status_code == 403
        http.headers["Origin"] = BASE
        assert (
            await http.post(URL + "/run", json=cmd(c["revision"], "exp/fifth", "play"))
        ).status_code == 409
        assert not calls
        first = await http.post(URL + "/run", json=initial)
        assert first.status_code == 200, first.text
        receipt = first.json()["row"]
        assert receipt["link"] and receipt["amount"] == 5 and receipt["priceVersion"] == 2
        assert "identity" not in receipt
        assert first.json()["reply"] == "reply-only"
        data = (await http.get(URL)).text
        assert all(s not in data for s in ("reply-only", "question-only", "unused"))
        assert (await http.post(URL + "/run", json=initial)).status_code == 409
        one = await cfg()
        url = "/api/v1/model-listings/exp/fifth"
        listing = dict(display_name="代码助手", vendor="WORK", hidden=False, capabilities=["chat"])
        header = {"X-Config-Revision": str(one["revision"]), "X-Max-Output": "333"}
        r = await http.put(url, json=listing, headers=header)
        assert r.status_code == 200, r.text
        assert (await http.put(url, json=listing, headers=header)).status_code == 409
        assert "exp/fifth" not in (await http.get("/api/v1/marketplace")).text
        assert "代码助手" in (await http.get("/api/v1/catalog/products")).text
        route_url = "/api/v1/routing/internal"
        c = await cfg()
        binding = dict(target="exp/sixth", enabled=True, alias="fifth", revision=c["revision"])
        written = await http.put(
            route_url, json=binding, headers={"X-Config-Revision": str(c["revision"])}
        )
        assert written.status_code == 200, written.text
        # A publication through the ordinary price book must invalidate a pending call.
        prior = await cfg()
        content = (await http.get("/api/v1/price-books/current")).json()["content"]
        content["channels"]["supply-fifth"]["cost"]["input"] = 4000000
        await _publish(http, ops, finance, content)
        assert (
            await http.post(URL + "/run", json=cmd(prior["revision"], "exp/sixth", "play"))
        ).status_code == 409
        c = await cfg()
        current = cmd(c["revision"], "exp/sixth", "play")
        played = await http.post(URL + "/run", json=current)
        assert played.status_code == 200, played.text
        r2 = played.json()["row"]
        assert r2["channel"] == "supply-fifth" and r2["limit"] == 333
        assert r2["priceVersion"] == 3 and r2["amount"] == 11
        assert (await http.post(URL + "/run", json=current)).status_code == 409
        assert calls == ["custom-fifth"] * 2
        # Independent ClickHouse read, not the adapter's response.
        rows = await ch.query(
            "SELECT price_version,cost_micros,bill_micros FROM usage_event FINAL "
            "ORDER BY price_version"
        )
        assert [
            (int(x["price_version"]), int(x["cost_micros"]), x["bill_micros"]) for x in rows
        ] == [(2, 5, None), (3, 11, None)]
        assert len((await http.get("/api/v1/lens/traces/" + r2["id"])).json()) == 6
        assert len((await http.get("/api/v1/lens/traces/" + r2["link"])).json()) == 2
        # Role without the employee/project scope must not spend the owner's allowance.
        other = idp.headers("other", ["platform_admin"])
        await http.get("/api/v1/me", headers=other)
        assert (await http.get(URL, headers=other)).status_code == 403
        for resource in ("channels", "catalog/products", "model-listings", "routing"):
            resp = await http.get("/api/v1/" + resource, headers=other)
            assert resp.status_code == 200
            assert "exp/fifth" not in resp.text, resource
        detail = "/api/v1/channels/" + c["channels"]["fifth"]["id"]
        assert (await http.get(detail + "/health", headers=other)).status_code == 403
        assert (
            await http.patch(detail, headers=other, json={"status": "disabled"})
        ).status_code == 403
        assert (await http.put(url, headers=other, json=listing)).status_code == 403
        assert (await http.put(route_url, headers=other, json=binding)).status_code == 403
        assert (
            await http.get("/api/v1/lens/traces/" + r2["link"], headers=other)
        ).status_code == 403
        async with sessionmaker.begin() as db:
            role = await db.scalar(select(StaffRole.id).where(StaffRole.code == "personal_plans"))
            user = await db.scalar(
                select(StaffAccount.id).where(StaffAccount.idp_subject == "other")
            )
            db.add(StaffRoleMember(role_id=role, account_id=user, granted_by="test"))
        assert (await http.get(URL, headers=other)).json()["ready"] is False
        assert (
            await http.post(URL + "/run", json=cmd(c["revision"]), headers=other)
        ).status_code == 403
        channel = "/api/v1/channels/" + c["channels"]["fifth"]["id"]
        header = {"X-Config-Revision": str(c["revision"])}
        assert (
            await http.patch(channel, json={"base_url": "https://invalid.example"}, headers=header)
        ).status_code == 422
        results = await asyncio.gather(
            *(http.patch(channel, json={"status": "disabled"}, headers=header) for _ in range(2))
        )
        assert sorted(r.status_code for r in results) == [200, 409]
        new = await cfg()
        assert (
            await http.post(URL + "/run", json=cmd(new["revision"], "exp/sixth", "play"))
        ).status_code == 409
        assert (
            await http.patch(
                channel,
                json={"status": "active"},
                headers={"X-Config-Revision": str(new["revision"])},
            )
        ).status_code == 200
        async with sessionmaker.begin() as db:
            token = await db.get(ApiToken, uuid.UUID(identity["token_id"]))
            assert token
            token.models = ["exp/sixth"]
        assert (
            await http.post(URL + "/run", json=cmd((await cfg())["revision"], "exp/sixth", "play"))
        ).status_code == 403
        assert len(calls) == 2
        dept_url = "/api/v1/departments/" + identity["principal_id"] + "/experiment-access"
        closed = await http.put(dept_url, json=dict(enabled=False, note="测试停用部门实验权限"))
        assert closed.status_code == 200
        assert not (await http.get(URL)).json()["ready"]
        assert (
            await http.post(URL + "/run", json=cmd((await cfg())["revision"], "sixth"))
        ).status_code == 403
        assert len(calls) == 2
        rev = (await cfg())["revision"]
        rotate = await http.put(
            url_conn + "/" + connection.json()["id"],
            headers={"X-Config-Revision": str(rev)},
            json={"revision": 1, "secret": "replacement"},
        )
        assert rotate.status_code == 200 and "replacement" not in rotate.text
        rotated = await cfg()
        assert rotated["channels"]["fifth"]["credentialVersion"] == 2
        assert not rotated["models"]["fifth"]["checked"]
        assert not rotated["models"]["fifth"]["available"]
        # The disabled transport must not expose or let the generic catalog modify a private row.
        transport_lock = app.state.personal_lock
        try:
            app.state.personal_lock = None
            assert "exp/fifth" not in (await http.get("/api/v1/model-listings")).text
            assert (await http.put(url, json=listing)).status_code == 403
            assert not any(
                "personal_plan:" in p
                for p in (await http.get("/api/v1/me")).json()["global_permissions"]
            )
        finally:
            app.state.personal_lock = transport_lock
        assert (
            await http.put(dept_url, json=dict(enabled=True, note="恢复实验权限"))
        ).status_code == 200
        replacement = await http.put(
            URL + "/scope", json=dict(project_id=project, name="变更范围", models=["exp/fifth"])
        )
        assert replacement.status_code == 200, replacement.text
        async with sessionmaker() as db:
            old = await db.get(ApiToken, uuid.UUID(identity["token_id"]))
            assert old and old.revoked_at is not None
        assert (await http.get(URL)).json()["scope"]["models"] == ["exp/fifth"]
