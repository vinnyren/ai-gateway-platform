"""渠道管理与投影（cleanroom/channels.md）、内部实验渠道的三道硬隔离与巡检（ADR-0018）。"""

import base64
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_customer_org import _opened

from gw_contracts.clickhouse import ClickHouse
from portal_api import channels
from portal_api import experiment_guard as guard
from portal_api.main import create_app
from portal_api.models import AuditLog, Channel, ChannelStatus
from portal_api.projection import sync_team_models, team_id_for, team_id_for_org
from portal_api.settings import Settings

ADMIN = "adm-1"
SECRET = "sk-upstream-very-secret"


def _kek() -> str:
    return "k1:" + base64.b64encode(os.urandom(32)).decode()


@pytest.fixture
def staff(idp: FakeIdP) -> dict[str, dict[str, str]]:
    return {
        "ops": idp.headers("ops-1", ["operations"]),
        "fin": idp.headers("fin-1", ["finance"]),
        "compliance": idp.headers("cmp-1", ["compliance"]),
        "admin": idp.headers(ADMIN, ["platform_admin"]),
        "auditor": idp.headers("aud-1", ["auditor"]),
    }


@pytest.fixture
def settings() -> Settings:
    return Settings(channel_kek=SecretStr(_kek()))


def _client(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    clickhouse: ClickHouse | None = None,
) -> httpx.AsyncClient:
    app = create_app(
        settings,
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
        clickhouse=clickhouse,
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://portal")


@pytest.fixture
async def client(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(settings, sessionmaker, idp, litellm) as c:
        yield c


def _official(**overrides: Any) -> dict[str, Any]:
    return {
        "name": "ds-official",
        "model": "deepseek-chat",
        "compliance_level": "official",
        "provider": "deepseek",
        "upstream_model": "deepseek-chat",
        "secret": SECRET,
        "weight": 3,
        "priority": 1,
    } | overrides


def _experiment(**overrides: Any) -> dict[str, Any]:
    return {
        "name": "cpa-claude",
        "model": "exp/claude-sonnet",
        "compliance_level": "internal_experiment",
        "provider": "openai_compatible",
        "upstream_model": "claude-sonnet-4-5",
        "base_url": "http://cliproxyapi.gw-experiment.svc:8317/v1",
        "secret": "cpa-client-key",
    } | overrides


async def _publish(
    client: httpx.AsyncClient, staff: dict[str, dict[str, str]], content: dict[str, Any]
) -> None:
    r = await client.post(
        "/api/v1/price-books/publish-requests",
        json={"content": content, "reason": "调价"},
        headers=staff["ops"],
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        f"/api/v1/approvals/{r.json()['id']}/approve", json={}, headers=staff["fin"]
    )
    assert r.status_code == 200, r.text


def _book(channel_cost: dict[str, Any] | None) -> dict[str, Any]:
    book: dict[str, Any] = {
        "tiers": {"standard": 1_000_000},
        "models": {
            "deepseek-chat": {
                "base_cost": {"currency": "CNY", "input": 2_000_000, "output": 8_000_000},
                "ratio_ppm": 1_500_000,
            }
        },
    }
    if channel_cost is not None:
        book["channels"] = {"ds-official": {"model": "deepseek-chat", "cost": channel_cost}}
    return book


async def test_create_projects_deployment_without_echoing_secret(
    client: httpx.AsyncClient,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    r = await client.post("/api/v1/channels", json=_official(), headers=staff["ops"])
    assert r.status_code == 201, r.text
    body = r.json()
    assert SECRET not in r.text
    assert (body["has_secret"], body["status"], body["projection_error"]) == (True, "active", None)
    assert body["projected_at"] is not None

    deployment = litellm.deployments["ds-official"]
    assert deployment["model_name"] == "deepseek-chat"
    assert deployment["litellm_params"] == {
        "model": "deepseek/deepseek-chat",
        "api_key": SECRET,
        "weight": 3,
        "order": 2,
    }
    assert deployment["model_info"] == {
        "id": "ds-official",
        "access_groups": ["gw-public"],
        "gw_compliance_level": "official",
        "mode": "chat",
        "gw_model_kind": "large_chat",
    }

    # 库里只有密文；审计快照只记「已设置」
    async with sessionmaker() as session:
        row = (await session.scalars(select(Channel))).one()
        assert row.secret_sealed is not None and SECRET.encode() not in row.secret_sealed
        created = select(AuditLog).where(AuditLog.action == "channel.create")
        logs = (await session.scalars(created)).all()
    after = logs[0].after
    assert len(logs) == 1 and after is not None and SECRET not in str(after) and after["has_secret"]

    listed = await client.get("/api/v1/channels", headers=staff["auditor"])
    assert listed.status_code == 200 and SECRET not in listed.text
    assert [c["name"] for c in listed.json()] == ["ds-official"]

    dup = await client.post("/api/v1/channels", json=_official(), headers=staff["ops"])
    assert dup.status_code == 409
    forbidden = await client.post(
        "/api/v1/channels", json=_official(name="x-2"), headers=staff["auditor"]
    )
    assert forbidden.status_code == 403


async def test_compliance_rules(
    client: httpx.AsyncClient, litellm: FakeLiteLLM, staff: dict[str, dict[str, str]]
) -> None:
    # 内部实验渠道只有平台管理员能建
    r = await client.post("/api/v1/channels", json=_experiment(), headers=staff["ops"])
    assert r.status_code == 403
    # 名字与合规等级必须匹配（ADR-0018）
    for bad in (
        _experiment(model="claude-sonnet"),
        _official(model="exp/deepseek-chat"),
        _official(name="Bad_Name"),
        _official(base_url="ftp://x"),
        _official(base_url="https://user:pw@x"),
    ):
        r = await client.post("/api/v1/channels", json=bad, headers=staff["admin"])
        assert r.status_code == 422, (bad, r.text)

    r = await client.post("/api/v1/channels", json=_experiment(), headers=staff["admin"])
    assert r.status_code == 201, r.text
    deployment = litellm.deployments["cpa-claude"]
    assert deployment["model_name"] == "exp/claude-sonnet"
    assert deployment["model_info"]["access_groups"] == ["internal-experiment"]
    assert deployment["litellm_params"]["model"] == "openai/claude-sonnet-4-5"
    assert deployment["litellm_params"]["api_base"].startswith("http://cliproxyapi")

    # 运营不能改实验渠道
    patch = await client.patch(
        f"/api/v1/channels/{r.json()['id']}", json={"weight": 2}, headers=staff["ops"]
    )
    assert patch.status_code == 403


def test_base_url_scheme() -> None:
    from gw_domain.catalog import ComplianceLevel

    channels.check_base_url("http://x:1/v1", ComplianceLevel.OFFICIAL, prod=False)
    channels.check_base_url("http://x:1/v1", ComplianceLevel.INTERNAL_EXPERIMENT, prod=True)
    with pytest.raises(channels.ChannelError):
        channels.check_base_url("http://x:1/v1", ComplianceLevel.OFFICIAL, prod=True)
    with pytest.raises(channels.ChannelError):
        channels.check_base_url("https:///nohost", ComplianceLevel.OFFICIAL, prod=True)


async def test_update_disable_archive(
    client: httpx.AsyncClient, litellm: FakeLiteLLM, staff: dict[str, dict[str, str]]
) -> None:
    channel_id = (
        await client.post(
            "/api/v1/channels",
            json=_official(base_url="https://api.deepseek.com"),
            headers=staff["ops"],
        )
    ).json()["id"]
    url = f"/api/v1/channels/{channel_id}"

    r = await client.patch(url, json={"weight": 7, "priority": 0}, headers=staff["ops"])
    assert r.status_code == 200, r.text
    params = litellm.deployments["ds-official"]["litellm_params"]
    assert (params["weight"], params["order"]) == (7, 1)
    assert litellm.deployment_calls[-1] == "/model/update"

    # 合并语义清不掉 api_base：投影器删除重建
    r = await client.patch(url, json={"clear_base_url": True}, headers=staff["ops"])
    assert r.status_code == 200 and r.json()["base_url"] is None
    assert "api_base" not in litellm.deployments["ds-official"]["litellm_params"]
    assert litellm.deployment_calls[-2:] == ["/model/delete", "/model/new"]

    r = await client.patch(url, json={"status": "disabled"}, headers=staff["ops"])
    assert r.json()["status"] == "disabled" and "ds-official" not in litellm.deployments
    r = await client.patch(url, json={"status": "active"}, headers=staff["ops"])
    assert "ds-official" in litellm.deployments
    assert litellm.deployments["ds-official"]["litellm_params"]["api_key"] == SECRET

    r = await client.put(f"{url}/secret", json={"secret": "sk-rotated"}, headers=staff["ops"])
    assert r.status_code == 200 and "sk-rotated" not in r.text
    assert litellm.deployments["ds-official"]["litellm_params"]["api_key"] == "sk-rotated"

    r = await client.patch(url, json={"status": "archived", "note": "下线"}, headers=staff["ops"])
    assert r.json()["status"] == "archived" and "ds-official" not in litellm.deployments
    again = await client.patch(url, json={"status": "active"}, headers=staff["ops"])
    assert again.status_code == 409


async def test_price_book_cost_is_synced(
    client: httpx.AsyncClient, litellm: FakeLiteLLM, staff: dict[str, dict[str, str]]
) -> None:
    await client.post("/api/v1/channels", json=_official(), headers=staff["ops"])
    assert "input_cost_per_token" not in litellm.deployments["ds-official"]["litellm_params"]

    # 渠道成本价（美元）× 汇率 → 元 / token
    cost = {
        "currency": "USD",
        "input": 280_000,
        "output": 420_000,
        "cache_read": 28_000,
        "per_request": 1000,
    }
    await _publish(client, staff, _book(cost) | {"fx_rates": {"USD": 7_100_000}})
    params = litellm.deployments["ds-official"]["litellm_params"]
    assert litellm.deployments["ds-official"]["model_info"]["gw_request_cost_micros"] == 7100
    assert params["input_cost_per_token"] == pytest.approx(280_000 * 7.1 / 1e12)
    assert params["output_cost_per_token"] == pytest.approx(420_000 * 7.1 / 1e12)
    assert params["cache_read_input_token_cost"] == pytest.approx(28_000 * 7.1 / 1e12)

    # 新价目表不再给这条渠道定价：成本字段要清掉（删除重建），凭证仍在
    await _publish(client, staff, _book(None))
    params = litellm.deployments["ds-official"]["litellm_params"]
    assert "input_cost_per_token" not in params and params["api_key"] == SECRET
    assert "gw_request_cost_micros" not in litellm.deployments["ds-official"]["model_info"]


async def test_projection_failure_is_recorded_and_retried(
    client: httpx.AsyncClient,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    litellm.fail_next["/model/new"] = 503
    r = await client.post("/api/v1/channels", json=_official(), headers=staff["ops"])
    assert r.status_code == 201
    assert r.json()["projection_error"] and r.json()["projected_at"] is None
    assert "ds-official" not in litellm.deployments

    errors = await channels.project_all(
        sessionmaker, litellm.admin(), channels.SecretBox.from_settings(settings)
    )
    assert errors == {}
    got = (await client.get(f"/api/v1/channels/{r.json()['id']}", headers=staff["ops"])).json()
    assert got["projection_error"] is None and "ds-official" in litellm.deployments

    # 没有主密钥就无法解开凭证：记为投影错误，不把部署改成无凭证
    errors = await channels.project_all(sessionmaker, litellm.admin(), None)
    assert "KEK" in errors["ds-official"]
    assert litellm.deployments["ds-official"]["litellm_params"]["api_key"] == SECRET


async def test_undecryptable_secret_does_not_block_other_channels(
    client: httpx.AsyncClient,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    await client.post("/api/v1/channels", json=_official(), headers=staff["ops"])
    await client.post(
        "/api/v1/channels", json=_official(name="ds-backup", weight=2), headers=staff["ops"]
    )
    async with sessionmaker() as session, session.begin():
        broken = (await session.scalars(select(Channel).where(Channel.name == "ds-official"))).one()
        broken.secret_kek = "retired"  # 主密钥轮换后已不在 key ring 里
        backup = (await session.scalars(select(Channel).where(Channel.name == "ds-backup"))).one()
        backup.status = ChannelStatus.DISABLED

    errors = await channels.project_all(
        sessionmaker, litellm.admin(), channels.SecretBox.from_settings(settings)
    )
    assert list(errors) == ["ds-official"] and "decrypted" in errors["ds-official"]
    assert "ds-backup" not in litellm.deployments  # 后面的渠道照常重放（停用即删除部署）
    async with sessionmaker() as session:
        row = (await session.scalars(select(Channel).where(Channel.name == "ds-official"))).one()
    assert row.projection_error is not None and "decrypted" in row.projection_error


async def test_secret_requires_kek(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
) -> None:
    async with _client(Settings(), sessionmaker, idp, litellm) as c:
        r = await c.post("/api/v1/channels", json=_official(), headers=staff["ops"])
        assert r.status_code == 503
        # 不带凭证的渠道（如工作负载身份访问的云上游）不需要主密钥
        r = await c.post(
            "/api/v1/channels",
            json=_official(provider="bedrock", upstream_model="x", secret=None),
            headers=staff["ops"],
        )
        assert r.status_code == 201, r.text
        assert "api_key" not in litellm.deployments["ds-official"]["litellm_params"]


async def test_team_whitelists_and_token_rules(
    client: httpx.AsyncClient,
    litellm: FakeLiteLLM,
    idp: FakeIdP,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    # 部门：默认只有 gw-public；白名单含 exp/ 模型须先开通实验权限
    dept = (
        await client.post("/api/v1/departments", json={"name": "研发部"}, headers=staff["admin"])
    ).json()
    team = team_id_for(uuid.UUID(dept["id"]))
    assert litellm.teams[team]["models"] == ["gw-public"]
    emp = await client.post(
        f"/api/v1/departments/{dept['id']}/employees",
        json={"idp_subject": "carol", "display_name": "Carol"},
        headers=staff["admin"],
    )
    issue = {"alias": "exp", "employee_id": emp.json()["id"], "models": ["exp/claude-sonnet"]}
    r = await client.post(
        f"/api/v1/departments/{dept['id']}/tokens", json=issue, headers=staff["admin"]
    )
    assert r.status_code == 422, r.text

    access = f"/api/v1/departments/{dept['id']}/experiment-access"
    r = await client.put(access, json={"enabled": True, "note": "PoC"}, headers=staff["ops"])
    assert r.status_code == 403
    r = await client.put(access, json={"enabled": True, "note": "PoC"}, headers=staff["admin"])
    assert r.status_code == 200 and r.json()["experiment_access"] is True
    assert litellm.teams[team]["models"] == ["gw-public", "internal-experiment"]
    r = await client.post(
        f"/api/v1/departments/{dept['id']}/tokens", json=issue, headers=staff["admin"]
    )
    assert r.status_code == 201, r.text

    # 客户组织：team 恒为 gw-public；令牌白名单不得含 exp/ 模型
    org = await _opened(client, idp, staff, sessionmaker)
    assert litellm.teams[team_id_for_org(uuid.UUID(org["id"]))]["models"] == ["gw-public"]
    r = await client.post(
        f"/api/v1/customer-orgs/{org['id']}/tokens",
        json={"alias": "x", "models": ["deepseek-chat", "exp/claude-sonnet"]},
        headers=idp.customer_headers("alice"),
    )
    assert r.status_code == 422, r.text

    # 有人在 LiteLLM 上把客户 team 改宽了：同步任务改回
    org_team = team_id_for_org(uuid.UUID(org["id"]))
    litellm.teams[org_team]["models"] = []
    litellm.teams[team]["models"] = ["gw-public"]
    fixed = await sync_team_models(sessionmaker, litellm.admin())
    assert sorted(fixed) == sorted([org_team, team])
    assert litellm.teams[org_team]["models"] == ["gw-public"]
    assert litellm.teams[team]["models"] == ["gw-public", "internal-experiment"]


async def test_experiment_guard(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    settings: Settings,
    ch: ClickHouse,
) -> None:
    async with _client(settings, sessionmaker, idp, litellm, ch) as client:
        await client.post("/api/v1/channels", json=_experiment(), headers=staff["admin"])
        await client.post("/api/v1/channels", json=_official(), headers=staff["ops"])
        org = await _opened(client, idp, staff, sessionmaker)

        clean = await guard.run(sessionmaker, litellm.admin(), ch)
        assert clean.violations == [] and clean.fixed_teams == []

        listed = (await client.get("/api/v1/channels", headers=staff["ops"])).json()
        health = await client.get(
            f"/api/v1/channels/{listed[0]['id']}/health", headers=staff["ops"]
        )
        assert health.status_code == 200 and health.json()["status"] == "idle"

    # 三种违规：部署挂错组、客户 team 白名单被清空、客户组织调用了实验渠道
    litellm.deployments["cpa-claude"]["model_info"]["access_groups"] = ["gw-public"]
    org_team = team_id_for_org(uuid.UUID(org["id"]))
    litellm.teams[org_team]["models"] = []
    now = datetime.now(UTC)
    await ch.insert(
        "usage_event",
        [
            {
                "call_id": "c-1",
                "principal_kind": "customer_org",
                "principal_id": org["id"],
                "token_id": "t-1",
                "model": "deepseek-chat",
                "channel_id": "cpa-claude",
                "succeeded": True,
                "occurred_at": now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            }
        ],
    )
    report = await guard.run(sessionmaker, litellm.admin(), ch, now)
    joined = "\n".join(report.violations)
    assert "deployment cpa-claude" in joined
    assert f"team {org_team}" in joined
    assert f"customer org {org['id']} made 1 experiment calls" in joined
    assert report.fixed_teams == [org_team] and litellm.teams[org_team]["models"] == ["gw-public"]
    async with sessionmaker() as session:
        logs = (
            await session.scalars(
                select(AuditLog).where(AuditLog.action == "experiment_guard.violation")
            )
        ).all()
    after = logs[0].after
    assert len(logs) == 1 and after is not None
    violations = after["violations"]
    assert isinstance(violations, list) and len(violations) == 3


@pytest.mark.parametrize(
    ("kind", "provider", "mode", "extra"),
    [
        ("small_chat", "deepseek", "chat", {}),
        ("image_generation", "openai", "image_generation", {}),
        ("transcription", "openai_compatible", "audio_transcription", {}),
        ("embedding", "openai_compatible", "embedding", {"dimensions": 1024}),
        ("rerank", "hosted_vllm", "rerank", {"max_documents": 32}),
    ],
)
async def test_protocol_limits_and_marketplace(
    sessionmaker: async_sessionmaker[AsyncSession],
    client: httpx.AsyncClient,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    kind: str,
    provider: str,
    mode: str,
    extra: dict[str, int],
) -> None:
    endpoint = "/api/v1/channels"
    body = _official(
        model_kind=kind,
        provider=provider,
        base_url="https://service.invalid/v1",
        rpm=240,
        tpm=120000,
        max_retries=0,
        timeout_seconds=45,
        context_tokens=8192,
        **extra,
    )
    r = await client.post(endpoint, json=body, headers=staff["ops"])
    assert r.status_code == 201, r.text
    assert r.json()["model_kind"] == kind and SECRET not in r.text
    projected = litellm.deployments[body["name"]]
    params = projected["litellm_params"]
    assert (params["rpm"], params["tpm"], params["timeout"], params["max_retries"]) == (
        240,
        120000,
        45,
        0,
    )
    assert params.get("allowed_openai_params") == (["dimensions"] if kind == "embedding" else None)
    info = projected["model_info"]
    assert (info["mode"], info["gw_model_kind"], info["gw_context_tokens"]) == (mode, kind, 8192)
    for key, value in extra.items():
        assert info["gw_" + key] == value
    await _publish(client, staff, _book(None))
    from sqlalchemy import text

    async with sessionmaker.begin() as s:
        await s.execute(
            text("INSERT INTO catalog_release(model,legacy) VALUES (:model,true)"),
            {"model": body["model"]},
        )
    market = await client.get("/api/v1/marketplace")
    model = market.json()["models"][0]
    assert model["model_kind"] == kind and model["capabilities"] == [mode]
    assert model["context_tokens"] == 8192 and "service.invalid" not in market.text
    url = endpoint + "/" + r.json()["id"]
    updated = await client.patch(
        url, json={"max_retries": None, "context_tokens": None}, headers=staff["ops"]
    )
    assert updated.status_code == 200 and updated.json()["rpm"] == 240
    assert litellm.deployment_calls[-2:] == ["/model/delete", "/model/new"]
    current = litellm.deployments[body["name"]]
    assert "max_retries" not in current["litellm_params"]
    assert "gw_context_tokens" not in current["model_info"]
    assert (
        await client.patch(url, json={"model_kind": "large_chat"}, headers=staff["ops"])
    ).status_code == 422


async def test_channel_alias_and_protocol_guardrails(
    client: httpx.AsyncClient, staff: dict[str, dict[str, str]]
) -> None:
    endpoint = "/api/v1/channels"
    ops = staff["ops"]
    body = _official(provider="openai", model_kind="embedding", dimensions=768)
    r = await client.post(endpoint, json=body, headers=ops)
    assert r.status_code == 201
    for invalid in (
        _official(name="chat-peer"),
        body | {"name": "bad-peer", "dimensions": 1536},
        _official(model="other", name="rr", provider="openai", model_kind="rerank"),
        _official(model="other", name="no-base", provider="openai_compatible"),
        _official(model="other", name="bad-limits", max_documents=10),
        _official(model="other", name="bad-rpm", rpm=0),
        _official(model="other", name="bad-retries", max_retries=-1),
        _official(model="other", name="bad-timeout", timeout_seconds=True),
    ):
        denied = await client.post(endpoint, json=invalid, headers=ops)
        assert denied.status_code == 422, denied.text
    assert (
        await client.post(endpoint, json=body | {"name": "good-peer"}, headers=ops)
    ).status_code == 201
    url = endpoint + "/" + r.json()["id"]
    for patch in ({"dimensions": None}, {"max_documents": 12}):
        assert (await client.patch(url, json=patch, headers=ops)).status_code == 422


async def test_expired_channel_removed_and_rotated(
    client: httpx.AsyncClient,
    litellm: FakeLiteLLM,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> None:
    import uuid
    from datetime import UTC, datetime

    config = (await client.post("/api/v1/channels", json=_official(), headers=staff["ops"])).json()
    assert config["secret_version"] == 1
    target = f"/api/v1/channels/{config['id']}/secret"
    denied = await client.put(
        target,
        json={"secret": "fixture", "expires_at": "2000-01-01T00:00:00Z"},
        headers=staff["ops"],
    )
    assert denied.status_code == 422
    async with sessionmaker.begin() as s:
        record = await s.get(Channel, uuid.UUID(config["id"]))
        assert record
        record.secret_expires_at = datetime(2000, 1, 1, tzinfo=UTC)
    err = await channels.project_all(
        sessionmaker, litellm.admin(), channels.SecretBox.from_settings(settings)
    )
    assert "到期" in err["ds-official"] and "ds-official" not in litellm.deployments
    resp = await client.put(
        target,
        json={"secret": "fixture-renewed", "expires_at": "2098-01-01T00:00:00Z"},
        headers=staff["ops"],
    )
    assert resp.status_code < 300 and "fixture-renewed" not in resp.text
    detail = await client.get(target.removesuffix("/secret"), headers=staff["ops"])
    assert detail.json()["secret_version"] == 2 and "ds-official" in litellm.deployments
