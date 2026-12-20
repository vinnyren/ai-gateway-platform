"""Exercise service registration without pre-provisioned settings."""

import uuid
from typing import Any

import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_channels import _client, _kek, _official

from portal_api import service_endpoints, supplier
from portal_api.settings import Settings

BASE = "/api/v1/gateway/endpoints"


async def test_review_registry_and_live_consumers(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    idp: FakeIdP,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(channel_kek=SecretStr(_kek()))
    manager = idp.headers("one", ["platform_admin"])
    other = idp.headers("two", ["platform_admin"])
    unprivileged = idp.headers("user", ["employee"])
    async with _client(settings, sessionmaker, idp, litellm) as http:
        assert (await http.get(BASE, headers=unprivileged)).status_code == 403
        assert (await http.get(BASE, headers=manager)).json() == []
        assert (await http.get("/api/v1/supplier-endpoints", headers=manager)).json() == []
        for path in ("coding/v3", "tokenplan/personal", "BASE/v1", "base/v1/chat"):
            if path == "BASE/v1":
                from portal_api.release_models import ProviderConnection

                async with sessionmaker.begin() as db:
                    db.add(
                        ProviderConnection(
                            id=uuid.uuid4(),
                            personal_owner="test",
                            name="separate",
                            provider="openai_compatible",
                            base_url="https://models.example.org/base/v1",
                            compliance_level="internal_experiment",
                            secret_kek="unused",
                            secret_sealed=b"test",
                        )
                    )
            personal_url = "https://models.example.org/" + path
            response = await http.post(
                BASE,
                headers=manager,
                json=dict(
                    kind="subscription", name="example", url=personal_url, note="核验个人隔离"
                ),
            )
            assert response.status_code in (409, 422), response.text
            response = await http.post(
                "/api/v1/channels", headers=manager, json=_official(base_url=personal_url)
            )
            assert response.status_code in (409, 422), response.text
        url = "https://models.example.org/v1"
        create = await http.post("/api/v1/channels", json=_official(base_url=url), headers=manager)
        assert create.status_code == 201, create.text
        key = create.json()["id"]
        trial = dict(kind="trial", channel_id=key, url=url, note="测试试跑")
        for invalid in (
            "https://different.example.org",
            "http://127.0.0.1",
            "https://private.local",
            "https://a.example.org?credential=x",
        ):
            res = await http.post(BASE, headers=manager, json=dict(trial, url=invalid))
            assert res.status_code in (409, 422)
        assert (await http.post(BASE, headers=unprivileged, json=trial)).status_code == 403

        async def approve(data: dict[str, Any]) -> str:
            response = await http.post(BASE, headers=manager, json=data)
            assert response.status_code == 201, response.text
            path = BASE + "/" + response.json()["id"] + "/decision"
            assert (await http.post(BASE, headers=manager, json=data)).status_code == 409
            decision = dict(action="activate", note="独立复核地址")
            assert (await http.post(path, headers=manager, json=decision)).status_code == 403
            assert (await http.post(path, headers=unprivileged, json=decision)).status_code == 403
            checked = await http.post(path, headers=other, json=decision)
            assert checked.status_code == 200, checked.text
            assert checked.json()["state"] == "active"
            assert (await http.post(path, headers=other, json=decision)).status_code == 409
            return str(path)

        path = await approve(trial)
        async with sessionmaker() as db:
            assert await service_endpoints.bound(db, uuid.UUID(key), "trial") == url
        stop = await http.post(
            path, headers=manager, json={"action": "revoke", "note": "停用该地址"}
        )
        assert stop.status_code == 200
        async with sessionmaker() as db:
            assert await service_endpoints.bound(db, uuid.UUID(key), "trial") is None
        for kind in ("agent", "mcp", "guard", "pass", "subscription"):
            await approve(dict(kind=kind, name="new", url=url + "/" + kind, note="登记服务"))
        async with sessionmaker() as db:
            active = await service_endpoints.configured(db, settings)
            assert set(active.gateway_targets) == {
                k + ".new" for k in ("agent", "mcp", "guard", "pass")
            }
            assert not settings.gateway_targets
            assert active.subscription_bases == [url + "/subscription"]
        plans = await http.get("/api/v1/supplier-endpoints", headers=manager)
        assert url + "/subscription" in plans.json()
        board = (await http.get("/api/v1/gateway/resources", headers=manager)).json()
        assert "mcp.new" in board["targets"]
        await approve(dict(trial, kind="supplier", url=url + "/usage"))
        await approve(dict(trial, kind="probe", url=url + "/collect"))
        seen = []

        async def pull(dest: str, **options: Any) -> supplier.SupplierSample:
            seen.append((dest, options["pin"]))
            return supplier.SupplierSample(remaining=25, allowance=100)

        monkeypatch.setattr(supplier, "fetch", pull)
        board_path = f"/api/v1/channels/{key}/supplier"
        status = (await http.get(board_path, headers=manager)).json()
        assert status["probe_service"] and status["adapter"] and not status["local"]
        update = dict(action="sync", note="刷新供应商快照", revision=status["control"]["revision"])
        assert (
            await http.post(
                board_path, headers=manager, json=dict(update, sample={"balance_micros": 50})
            )
        ).status_code == 403
        result = await http.post(board_path, headers=manager, json=update)
        assert result.status_code == 200, result.text
        assert seen == [(url + "/usage", True)]
        assert (await http.get(board_path, headers=manager)).json()["control"]["sample"][
            "remaining"
        ] == 25
