"""受控采集、门禁与月度题集复核。只使用进程内采集服务。"""

import json
import uuid

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_channels import _book, _client, _kek, _official, _publish
from test_probes import ROOT, _create, _sample

from portal_api import audit, supplier
from portal_api.probes import collector
from portal_api.settings import Settings


async def test_track_admission_price_and_weight(
    sessionmaker: async_sessionmaker[AsyncSession], litellm: FakeLiteLLM, idp: FakeIdP
) -> None:
    people = {
        k: idp.headers(k, [v])
        for k, v in {"ops": "operations", "admin": "platform_admin", "fin": "finance"}.items()
    }
    admin = people["admin"]
    async with _client(
        Settings(channel_kek=SecretStr(_kek())), sessionmaker, idp, litellm
    ) as client:
        wrong = await client.post(
            "/api/v1/channels",
            headers=admin,
            json=_official(
                compliance_level="domestic_subscription", base_url="https://api.invalid/v1"
            ),
        )
        assert wrong.status_code == 422 and "将走按量" in wrong.text, wrong.text
        mismatch = await client.post(
            "/api/v1/channels",
            headers=admin,
            json=_official(base_url="https://models.example.org/coding/v1"),
        )
        assert mismatch.status_code == 422
        created = await client.post(
            "/api/v1/channels", headers=people["ops"], json=_official(weight=20, rpm=400)
        )
        assert created.status_code == 201, created.text
        path = f"/api/v1/channels/{created.json()['id']}/supplier"
        await _publish(client, people, _book(None))

        async def act(action: str, revision: int, **fields: object) -> httpx.Response:
            return await client.post(
                path,
                headers=admin,
                json={"action": action, "revision": revision, "note": "演练", **fields},
            )

        result = await act("save", 0, policy={"daily_micros": 1000, "adaptive": True, "share": 60})
        assert result.status_code == 200, result.text
        assert (await act("sync", 0)).status_code == 409
        sample = {
            "balance_micros": 30,
            "queued": 11,
            "concurrent": 13,
            "input_micros": 3000000,
            "output_micros": 10000000,
        }
        result = await act("sync", 1, sample=sample)
        assert result.status_code == 200, result.text
        state = (await client.get(path, headers=admin)).json()
        assert (state["weight"], state["rpm"]) == (6, 120)
        assert "余额低于日预算保留线" in state["control"]["adjustment"]["reasons"]
        assert litellm.deployments["ds-official"]["litellm_params"]["weight"] == 6
        assert state["control"]["suggestion"]["input"] == 3000000
        result = await act("quote", 2)
        assert result.status_code == 200, result.text
        state = (await client.get(path, headers=admin)).json()["control"]
        assert state["approval_id"] and not state["suggestion"]
        result = await client.post(
            "/api/v1/approvals/" + state["approval_id"] + "/approve", json={}, headers=people["fin"]
        )
        assert result.status_code == 200, result.text
        assert (await act("sync", 3, sample={"balance_micros": 0})).status_code == 200
        assert "ds-official" not in litellm.deployments
        assert (await act("sync", 4, sample={"balance_micros": 1100})).status_code == 200
        assert "ds-official" in litellm.deployments
        assert (await act("gate", 5)).status_code == 200
        assert "ds-official" not in litellm.deployments
        assert (await act("admit", 6)).status_code == 409
        assert (await act("sync", 6, sample=sample | {"input_micros": 900000})).status_code == 200
        assert (await act("quote", 7)).status_code == 200
        state = (await client.get(path, headers=admin)).json()["control"]
        assert (await act("sync", 8, sample=sample | {"input_micros": 600000})).status_code == 200
        stale = await client.post(
            "/api/v1/approvals/" + state["approval_id"] + "/approve", json={}, headers=people["fin"]
        )
        assert stale.status_code == 409 and "上游报价" in stale.text, stale.text


async def test_capacity_and_mock_source() -> None:
    policy = supplier.SupplierPolicy(adaptive=True, share=40, borrow=True, daily_micros=100)
    assert supplier.adjust(policy, None, 88, 0).factor == 100
    assert supplier.adjust(policy, None, 90, 0).factor == 20
    assert supplier.adjust(policy, None, 1, 1).factor == 0
    source = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"allowance": 8, "remaining": 0})
    )
    with pytest.raises(ValueError):
        await supplier.fetch("http://supplier.invalid", source)
    sample = await supplier.fetch("https://supplier.invalid", source)
    assert supplier.adjust(policy, sample, 0, 0).factor == 0


async def test_monthly_edit_without_self_review(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    author, reviewer, third = [
        idp.headers(k, ["platform_admin"]) for k in ("author", "review", "third")
    ]
    target = await _create(client, author, "edited")
    path = f"{ROOT}/{target}"
    base = (await client.get(path + "/items", headers=author)).json()
    await client.post(path + "/profiles", headers=author, json={"note": "初版", "revision": 0})
    body = {"dataset": base["dataset"], "item": "C004", "a": 17, "b": 20, "note": "更换数据"}
    r = await client.post(path + "/items", headers=author, json=body)
    assert r.status_code == 200, r.text
    assert (await client.post(path + "/items", headers=author, json=body)).status_code == 409
    approve = path + "/items/" + str(r.json()) + "/review"
    decision = {"approve": True, "note": "核对余数"}
    assert (await client.post(approve, headers=author, json=decision)).status_code == 403
    assert (await client.post(approve, headers=reviewer, json=decision)).json() == "final"
    assert (await client.post(approve, headers=reviewer, json=decision)).status_code == 403
    assert (await client.post(approve, headers=third, json=decision)).json() == "approved"
    assert (await client.post(approve, headers=third, json=decision)).status_code == 409
    board = (await client.get(path, headers=author)).json()
    assert board["admission"] == "expired" and board["dataset"] != base["dataset"]
    new = (await client.get(path + "/items", headers=author)).json()
    assert new["history"][0]["expected"] == (17**2 + 20) % 97
    assert (await client.post(path + "/items", headers=author, json=body)).status_code == 409
    result = await client.post(
        path + "/profiles",
        headers=author,
        json={"note": "校准修订版", "revision": board["revision"]},
    )
    assert result.status_code == 201, result.text
    event = await client.post(
        path + "/dispatch", headers=author, json={"note": "事件", "revision": result.json()}
    )
    assert event.status_code == 201, event.text
    run = (await client.get(path, headers=author)).json()["history"][0]
    assert run["trigger"] == "event" and run["measurement"]["verdict"] == "pass"


async def test_formal_collector_in_process(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    headers = idp.headers("admin", ["platform_admin"])
    target = await _create(client, headers, "inspected")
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
        json={"revision": 0, "note": "授权样本", "evidence": evidence},
    )
    assert result.status_code == 201, result.text
    event = await client.post(
        path + "/dispatch", headers=headers, json={"revision": result.json(), "note": "投诉"}
    )
    assert event.status_code == 201, event.text
    job = event.json()

    def mock(req: httpx.Request) -> httpx.Response:
        sent = json.loads(req.content)
        assert sent["request_id"] == job and len(sent["items"]) == 530
        assert all(set(q) == {"key", "prompt"} for q in sent["items"])
        return httpx.Response(200, json=_sample(target).model_dump(mode="json"))

    settings = Settings(
        env="prod", probe_collectors={"inspected": "https://adapter.invalid/sample"}
    )
    actor = audit.Actor("system:probe", "system")
    assert await collector.dispatch(
        sessionmaker, settings, uuid.UUID(target), job, actor, httpx.MockTransport(mock)
    )
    assert not await collector.dispatch(
        sessionmaker, settings, uuid.UUID(target), job, actor, httpx.MockTransport(mock)
    )
    board = (await client.get(path, headers=headers)).json()
    assert not board["awaiting"] and board["admission"] == "eligible"


async def test_failure_measurement_scoping_recheck_and_dedup(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from datetime import UTC, datetime, timedelta

    from test_plans_api import _active_org

    from portal_api.models import UsageRecord

    org = await _active_org(client, idp, sessionmaker, "alice")
    other = await _active_org(client, idp, sessionmaker, "bob")
    own = idp.customer_headers("alice")
    fin = idp.headers("finance", ["finance"])
    checker = idp.headers("admin", ["platform_admin"])
    now = datetime.now(UTC) - timedelta(minutes=30)
    async with sessionmaker.begin() as session:
        for n in range(8):
            session.add(
                UsageRecord(
                    settle_key=f"usage:{n}",
                    call_id=f"call-{n}",
                    customer_org_id=other if n == 3 else org,
                    token_id=f"token-{n}",
                    model="alpha" if n != 5 else "beta",
                    channel_id="test",
                    usage={},
                    usage_source="real",
                    succeeded=n in (1, 6),
                    price_tier="standard",
                    bill_micros=0,
                    occurred_at=now + timedelta(seconds=70 * n),
                )
            )
    await client.get("/api/v1/me", headers=fin)
    operator = (await client.get("/api/v1/commerce", headers=fin)).json()["operators"][0]["id"]
    url = f"/api/v1/customer-orgs/{org}/tickets"
    refs = []
    for n in (2, 4):
        payload = {
            "request_id": str(uuid.uuid4()),
            "severity": "high",
            "subject": "核查",
            "note": "超时",
            "call_id": f"call-{n}",
        }
        assert (await client.post(url, headers=own, json=payload)).status_code == 200
        ref = url + "/" + payload["request_id"]
        refs.append(ref)
        assert (
            await client.post(
                ref, headers=fin, json={"action": "assign", "note": "接单", "assignee": operator}
            )
        ).status_code == 200
        assert (await client.get(ref + "/impact", headers=own)).status_code == 403
        assert (
            await client.get(ref.replace(str(org), str(other)) + "/impact", headers=fin)
        ).status_code == 404
        result = await client.get(ref + "/impact", headers=fin)
        assert result.status_code == 200, result.text
        w = result.json()["window"]
        assert (w["minutes"], w["failures"], w["keys"]) == (5, 2, 2)
    calc = {
        "action": "compensate",
        "note": "赔付",
        "tariff": {"per_minute": 1000000, "per_failure": 500000, "ceiling": 4500000},
        "micros": 4500000,
    }
    assert (
        await client.post(refs[0], headers=fin, json=calc | {"micros": 4510000})
    ).status_code == 409
    result = await client.post(refs[0], headers=fin, json=calc)
    assert result.status_code == 200, result.text
    assert (await client.post(refs[1], headers=fin, json=calc)).status_code == 409
    path = f"/api/v1/commerce?org_id={org}"
    first = next(
        t for t in (await client.get(path, headers=own)).json()["tickets"] if t["approval_id"]
    )
    assert first["assessment"]["amount"] == 4500000
    approve = "/api/v1/approvals/" + first["approval_id"] + "/approve"
    assert (await client.post(approve, headers=fin, json={})).status_code == 403
    assert (await client.post(approve, headers=checker, json={})).status_code == 200
    assert (await client.post(refs[1], headers=fin, json=calc)).status_code == 409


async def test_gate_requires_trial_independent_baseline_and_stops_on_failure(
    sessionmaker: async_sessionmaker[AsyncSession],
    litellm: FakeLiteLLM,
    idp: FakeIdP,
) -> None:
    from test_model_releases import ROTATED, _trial

    from portal_api.main import create_app

    app = create_app(
        Settings(channel_kek=SecretStr(_kek())),
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
    )
    app.state.model_trial_transport = httpx.MockTransport(_trial)
    people = {
        k: idp.headers(k, [v])
        for k, v in {"ops": "operations", "admin": "platform_admin", "fin": "finance"}.items()
    }
    admin = people["admin"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://portal"
    ) as client:
        await _publish(client, people, _book(None))
        base = "/api/v1/channels"
        release = "/api/v1/model-releases"
        direct = (
            await client.post(
                base,
                json=_official(name="source", upstream_model="next", provider="openai"),
                headers=admin,
            )
        ).json()["id"]
        small = (
            await client.post(
                base, json=_official(name="small", upstream_model="control"), headers=admin
            )
        ).json()["id"]
        target = (
            await client.post(
                base,
                json=_official(
                    name="gate", upstream_model="next", base_url="https://mock.invalid/v1"
                ),
                headers=people["ops"],
            )
        ).json()["id"]
        path = base + "/" + target + "/supplier"
        probes = ROOT + "/" + target
        update = {"revision": 0, "note": "上线", "action": "gate"}
        assert (await client.post(path, json=update, headers=admin)).status_code == 200
        assert "gate" not in litellm.deployments
        from datetime import UTC, datetime, timedelta

        deadline = (datetime.now(UTC) + timedelta(days=3)).isoformat()
        conn = (
            await client.post(
                release + "/connections",
                headers=admin,
                json={
                    "name": "trial",
                    "channel_id": target,
                    "secret": ROTATED,
                    "expires_at": deadline,
                },
            )
        ).json()
        pool = (
            await client.post(
                release + "/pools",
                headers=admin,
                json={"name": "trial", "connection_id": conn["id"], "rpm": 20, "tpm": 3000},
            )
        ).json()
        bind = await client.post(
            release + "/bindings",
            headers=admin,
            json={
                "channel_id": target,
                "pool_id": pool["id"],
                "unit": "tokens",
                "contract": "test",
                "rpm": 10,
                "tpm": 1000,
            },
        )
        assert bind.status_code == 200, bind.text
        saved = (await client.get(base + "/" + target, headers=admin)).json()
        assert datetime.fromisoformat(saved["secret_expires_at"]) == datetime.fromisoformat(
            deadline
        )
        trial = await client.post(
            release + "/bindings/" + target + "/trial",
            headers=admin,
            json={"candidate": "next", "revision": 1},
        )
        assert trial.json()["ok"], trial.text
        allow = {"revision": 1, "action": "admit", "note": "复核"}
        assert (await client.post(path, json=allow, headers=admin)).status_code == 409

        def sample(key: str, version: str = "next", bad: bool = False) -> dict[str, object]:
            return _sample(key, "degraded" if bad else "normal", version).model_dump(
                mode="json"
            ) | {"model": "deepseek-chat"}

        evidence = {
            "baseline": sample(direct),
            "positive": sample(direct),
            "negative": sample(small, "control", True),
        }
        profile = await client.post(
            probes + "/profiles",
            headers=admin,
            json={"revision": 0, "note": "正式建档", "evidence": evidence},
        )
        assert profile.status_code == 201, profile.text
        assert (await client.post(path, json=allow, headers=admin)).status_code == 409
        run = await client.post(
            probes + "/runs",
            headers=admin,
            json={"revision": profile.json(), "note": "验真", "evidence": sample(target)},
        )
        assert run.status_code == 201, run.text
        assert "gate" not in litellm.deployments
        allowed = await client.post(path, json=allow, headers=admin)
        assert allowed.status_code == 200, allowed.text
        assert "gate" in litellm.deployments
        failed = await client.post(
            probes + "/runs",
            headers=admin,
            json={"revision": run.json(), "note": "上游异常", "evidence": sample(target, bad=True)},
        )
        assert failed.status_code == 201, failed.text
        assert "gate" not in litellm.deployments
        board = (await client.get(base + "/" + target + "/guard", headers=admin)).json()
        assert board["status"]["state"] == "held"
        assert board["orders"][0]["category"] == "验真复核"
