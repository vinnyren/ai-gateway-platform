"""Full platform integration with a deterministic supplier at the last hop only."""

import asyncio
import os
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_price_book_api import _content, _publish

from gw_contracts.clickhouse import ClickHouse
from portal_api.main import create_app
from portal_api.models import ApiToken, StaffAccount, StaffRole, StaffRoleMember
from portal_api.settings import Settings
from tools.e2e import live_lab
from tools.e2e.live_lab import bootstrap, identity, ledger

BASE = "http://localhost:8890"
URL = "/api/v1/personal-plans"


async def test_real_registry_to_settlement(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    ch: ClickHouse,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        env="e2e", valkey_url=os.environ.get("WORKER_TEST_VALKEY_URL", "redis://localhost:6379/15")
    )
    app = create_app(
        settings,
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
        clickhouse=ch,
    )
    root = tmp_path / "local"
    binary = root / "node_modules/opencode-darwin-arm64/bin/opencode"
    await asyncio.to_thread(binary.parent.mkdir, parents=True)
    root.chmod(0o700)
    binary.touch()
    live_lab.mount_live(app, root, 8890)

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

    monkeypatch.setattr(live_lab, "credential", lambda p: "unused")
    monkeypatch.setattr(live_lab, "execute", execute)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
        await _publish(http, ops, finance, _content())
        await identity.seed_identity(app, users, BASE)
        http.headers.update(owner)

        async def cfg() -> dict[str, Any]:
            r = await http.get(URL)
            assert r.status_code == 200
            return dict(r.json()["config"])

        c = await cfg()
        assert not c["models"]["ark-1214"]["available"]
        assert (await http.get(URL, headers={"Host": "other.test"})).status_code == 403

        def cmd(revision: int, target: str = "ark-1214", action: str = "test") -> dict[str, Any]:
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
            await http.post(URL + "/run", json=cmd(c["revision"], "exp/ark-1214", "play"))
        ).status_code == 409
        assert not calls
        first = await http.post(URL + "/run", json=initial)
        assert first.status_code == 200, first.text
        receipt = first.json()["row"]
        assert receipt["link"] and receipt["amount"] == 5 and receipt["priceVersion"] == 2
        assert first.json()["reply"] == "reply-only"
        data = (await http.get(URL)).text
        assert all(s not in data for s in ("reply-only", "question-only", "unused"))
        assert (await http.post(URL + "/run", json=initial)).status_code == 409
        one = await cfg()
        url = "/api/v1/model-listings/exp/ark-1214"
        listing = dict(display_name="代码助手", vendor="ARK", hidden=False, capabilities=["chat"])
        header = {"X-Config-Revision": str(one["revision"]), "X-Max-Output": "333"}
        r = await http.put(url, json=listing, headers=header)
        assert r.status_code == 200, r.text
        assert (await http.put(url, json=listing, headers=header)).status_code == 409
        assert "exp/ark-1214" not in (await http.get("/api/v1/marketplace")).text
        assert "代码助手" in (await http.get("/api/v1/catalog/products")).text
        route_url = "/api/v1/routing/internal"
        c = await cfg()
        binding = dict(target="exp/ark-glm", enabled=True, alias="ark-1214", revision=c["revision"])
        written = await http.put(
            route_url, json=binding, headers={"X-Config-Revision": str(c["revision"])}
        )
        assert written.status_code == 200, written.text
        # A publication through the ordinary price book must invalidate a pending call.
        prior = await cfg()
        content = (await http.get("/api/v1/price-books/current")).json()["content"]
        content["channels"]["live-ark-1214"]["cost"]["input"] = 4000000
        await _publish(http, ops, finance, content)
        assert (
            await http.post(URL + "/run", json=cmd(prior["revision"], "exp/ark-glm", "play"))
        ).status_code == 409
        c = await cfg()
        current = cmd(c["revision"], "exp/ark-glm", "play")
        played = await http.post(URL + "/run", json=current)
        assert played.status_code == 200, played.text
        r2 = played.json()["row"]
        assert r2["channel"] == "live-ark-1214" and r2["limit"] == 333
        assert r2["priceVersion"] == 3 and r2["amount"] == 11
        assert (await http.post(URL + "/run", json=current)).status_code == 409
        assert calls == ["deepseek-v4-1-flash-1214"] * 2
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
            assert "exp/ark-1214" not in resp.text, resource
        detail = "/api/v1/channels/" + c["channels"]["ark-1214"]["id"]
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
        channel = "/api/v1/channels/" + c["channels"]["ark-1214"]["id"]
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
            await http.post(URL + "/run", json=cmd(new["revision"], "exp/ark-glm", "play"))
        ).status_code == 409
        assert (
            await http.patch(
                channel,
                json={"status": "active"},
                headers={"X-Config-Revision": str(new["revision"])},
            )
        ).status_code == 200
        async with sessionmaker.begin() as db:
            token = await db.get(ApiToken, uuid.UUID(app.state.live_identity["token_id"]))
            assert token
            token.models = ["exp/ark-glm"]
        assert (
            await http.post(
                URL + "/run", json=cmd((await cfg())["revision"], "exp/ark-glm", "play")
            )
        ).status_code == 403
        assert len(calls) == 2
        dept_url = (
            "/api/v1/departments/" + app.state.live_identity["principal_id"] + "/experiment-access"
        )
        closed = await http.put(dept_url, json=dict(enabled=False, note="测试停用部门实验权限"))
        assert closed.status_code == 200
        assert not (await http.get(URL)).json()["ready"]
        assert (
            await http.post(URL + "/run", json=cmd((await cfg())["revision"], "ark-glm"))
        ).status_code == 403
        await bootstrap.checkpoint(app)
        saved = bootstrap.load(root)
        assert saved["access"] == dict(
            enabled=False, models=["exp/ark-glm"], actions=["read", "manage", "invoke"]
        )
        assert len(calls) == 2
