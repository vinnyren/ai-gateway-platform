import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_channels import _book, _kek, _official, _publish

from gw_domain.catalog import ModelKind
from gw_domain.pricing import PriceRule, TokenPrices
from portal_api.main import create_app
from portal_api.model_trial import run_trial
from portal_api.models import AuditLog, Channel
from portal_api.settings import Settings

ROOT = "/api/v1/model-releases"
KEY = "synthetic-super-private"
ROTATED = "synthetic-rotated"


def _trial(request: httpx.Request) -> httpx.Response:
    assert request.headers["Authorization"] == "Bearer " + ROTATED
    data = json.loads(request.content)
    assert data["stream"] and data["tools"][0]["function"]["name"] == "ping"
    assert data["model"] == "next"
    chunk = {
        "model": data["model"],
        "usage": {"prompt_tokens": 31, "completion_tokens": 7, "total_tokens": 38},
        "choices": [{"delta": {"tool_calls": [{"function": {"name": "ping", "arguments": "{}"}}]}}],
    }
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
    )


@pytest.fixture
async def release_client(
    sessionmaker: async_sessionmaker[AsyncSession], idp: FakeIdP, litellm: FakeLiteLLM
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        Settings(channel_kek=SecretStr(_kek())),
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
    )
    app.state.model_trial_transport = httpx.MockTransport(_trial)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://portal"
    ) as c:
        yield c


async def test_shared_rotation_release_drift_retry_and_rollback(
    release_client: httpx.AsyncClient,
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    client = release_client
    staff = {
        "ops": idp.headers("ops", ["operations"]),
        "fin": idp.headers("fin", ["finance"]),
        "admin": idp.headers("admin", ["platform_admin"]),
    }

    async def call(
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        role: str = "ops",
        code: int = 200,
    ) -> Any:
        response = await client.request(method, path, json=body, headers=staff[role])
        assert response.status_code == code, response.text
        assert KEY not in response.text and ROTATED not in response.text
        return response.json()

    await _publish(client, staff, _book(None))
    dept = await call("POST", "/api/v1/departments", {"name": "测试组"}, "admin", 201)
    ids = []
    names = ["primary", "second", "overflow"]
    for name in names:
        row = await call(
            "POST",
            "/api/v1/channels",
            _official(name=name, base_url="https://mock.invalid/v1"),
            code=201,
        )
        ids.append(row["id"])
    create = {"name": "shared", "secret": KEY, "channel_id": ids[0]}
    await call("POST", ROOT + "/connections", create, "fin", 403)
    await call("POST", ROOT + "/connections", {"secret": KEY}, code=422)
    connection = await call("POST", ROOT + "/connections", create, code=201)
    pool = await call(
        "POST",
        ROOT + "/pools",
        {"connection_id": connection["id"], "name": "pool", "rpm": 20, "tpm": 1000},
        code=201,
    )
    for i, channel_id in enumerate(ids):
        await call(
            "POST",
            ROOT + "/bindings",
            {
                "channel_id": channel_id,
                "pool_id": pool["id"],
                "contract": "shared-chat",
                "unit": "tokens",
                "rpm": 10,
                "tpm": 500,
            },
            code=409 if i == 2 else 200,
        )
    await call("PUT", f"/api/v1/channels/{ids[0]}/secret", {"secret": KEY}, code=409)
    await call("PATCH", f"/api/v1/channels/{ids[0]}", {"upstream_model": "bypass"}, code=409)
    rotation = await call(
        "PUT", ROOT + "/connections/" + connection["id"], {"revision": 1, "secret": ROTATED}
    )
    assert sorted(rotation["channels"]) == names[:2] and not rotation["failures"]
    for name in names[:2]:
        assert litellm.deployments[name]["litellm_params"]["api_key"] == ROTATED
    await call(
        "PUT",
        ROOT + "/connections/" + connection["id"],
        {"revision": 1, "secret": "stale"},
        code=409,
    )

    route_path = f"/api/v1/channels/{ids[1]}"
    options = {"weight": 9, "priority": 3, "binding_revision": 2, "note": "调节分流"}
    await call("PATCH", route_path, options | {"note": ""}, code=409)
    await call("PATCH", route_path, options | {"base_url": "https://old.invalid"}, code=409)
    await call("PATCH", route_path, options)
    actual = litellm.deployments[names[1]]
    assert actual["litellm_params"]["weight"] == 9
    assert actual["litellm_params"]["order"] == 4
    assert actual["model_info"]["gw_release"]["revision"] == 3
    await call("PATCH", route_path, options, code=409)

    async def state() -> Any:
        return next(r for r in (await call("GET", ROOT))["bindings"] if r["channel_id"] == ids[0])

    assert (await state())["observed"] == {"revision": 2, "mismatch": []}
    path = ROOT + "/bindings/" + ids[0]
    other = ROOT + "/bindings/" + ids[1] + "/contract"
    correction = {"revision": 3, "contract": "independent-chat", "unit": "tokens"}
    await call("PUT", other, {**correction, "revision": 1}, code=409)
    await call("PUT", other, {**correction, "contract": "shared-chat"}, code=409)
    await call("PUT", other, correction)
    bindings = (await call("GET", ROOT))["bindings"]
    fixed = next(item for item in bindings if item["channel_id"] == ids[1])
    assert (fixed["contract"], fixed["revision"], fixed["trial"]) == ("independent-chat", 4, None)
    assert (await state())["contract"] == "shared-chat"

    async def advance(action: str, revision: int, code: int = 200) -> Any:
        return await call(
            "POST",
            path + "/stage",
            {
                "action": action,
                "revision": revision,
                "candidate": "next",
                "group_id": dept["id"],
                "percent": 3,
            },
            code=code,
        )

    await advance("group", 2, 409)
    trial = await call("POST", path + "/trial", {"candidate": "next", "revision": 2})
    assert trial["ok"] and trial["estimated_micros"] > 0
    await advance("live", 2, 409)
    litellm.fail_next["/model/update"] = 500
    failed = await advance("group", 2)
    assert "500" in failed["failures"]["primary"]
    await advance("canary", 3, 409)
    assert not (await advance("retry", 3))["failures"]
    deployment = litellm.deployments["primary"]
    assert deployment["model_info"]["gw_release"]["test_group"] == "department:" + dept["id"]
    await call("PATCH", f"/api/v1/channels/{ids[0]}", options | {"binding_revision": 3}, code=409)
    deployment["litellm_params"]["model"] = "deepseek/drift"
    assert "回读不一致" in (await advance("verify", 3))["failures"]["primary"]
    await advance("canary", 3, 409)
    await advance("retry", 3)
    deployment["litellm_params"]["model"] = "deepseek/new-drift"
    assert "放量前回读失败" in (await advance("canary", 3))["failures"]["primary"]
    assert (await state())["stage"] == "group"
    await advance("retry", 3)
    await advance("canary", 3)
    assert deployment["model_info"]["gw_release"]["percent"] == 3
    await advance("live", 4)
    assert deployment["litellm_params"]["model"] == "deepseek/next"
    await advance("rollback", 5)
    assert deployment["litellm_params"]["model"] == "deepseek/deepseek-chat"
    assert (await state())["observed"] == {"revision": 6, "mismatch": []}
    async with sessionmaker() as session:
        logs = list(
            await session.scalars(select(AuditLog).where(AuditLog.action.like("release.%")))
        )
    assert {"release.rotate", "release.trial", "release.rollback"} <= {row.action for row in logs}
    for log in logs:
        assert all(secret not in str((log.before, log.after)) for secret in (KEY, ROTATED))


@pytest.mark.parametrize("mode", ["embedding", "rerank"])
@pytest.mark.parametrize("invalid", ["", "duplicate", "malformed", "timeout"])
async def test_synthetic_retrieval_contract(mode: str, invalid: str) -> None:
    c = Channel(
        id=uuid.uuid4(),
        model_kind=ModelKind(mode),
        base_url="https://controlled.invalid/v1",
        dimensions=2,
    )

    def reply(req: httpx.Request) -> httpx.Response:
        if invalid == "timeout":
            raise httpx.ReadTimeout("secret")
        rows: list[dict[str, Any]] = [
            {"index": i, "embedding": [1.0, 0.1], "relevance_score": 0.9} for i in (1, 0)
        ]
        if invalid == "duplicate":
            rows[0]["index"] = 0
        if invalid == "malformed":
            rows[0].update({"embedding": [1.0], "relevance_score": "secret"})
        return httpx.Response(200, json={"data": rows, "results": rows, "body": "secret"})

    result = await run_trial(
        c, "next", "test", PriceRule(TokenPrices(0, 0), per_request=9), httpx.MockTransport(reply)
    )
    assert result.ok is (not invalid) and "secret" not in result.summary
    assert result.estimated_micros == (None if invalid else 9)


async def test_trial_denies_unconfigured_base(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PORTAL_MODEL_TRIAL_BASES", raising=False)
    result = await run_trial(
        Channel(base_url="https://invalid.test"), "v2", "test", PriceRule(TokenPrices(0, 0))
    )
    assert not result.ok and "未获" in result.summary
    result = await run_trial(
        Channel(base_url="https://gateway.example.org/v1"),
        "v2",
        "test",
        PriceRule(TokenPrices(0, 0)),
        httpx.MockTransport(_trial),
    )
    assert not result.ok and not result.simulated and "未获" in result.summary


@pytest.mark.parametrize("kind", [ModelKind.IMAGE, ModelKind.AUDIO])
async def test_media_trial(kind: ModelKind) -> None:
    c = Channel(id=uuid.uuid4(), model_kind=kind, base_url="https://controlled.invalid/v1")

    def reply(req: httpx.Request) -> httpx.Response:
        if kind == ModelKind.AUDIO:
            assert req.url.path == "/v1/audio/transcriptions" and b"RIFF" in req.content
            return httpx.Response(200, json={"text": ""})
        assert req.url.path == "/v1/images/generations"
        return httpx.Response(200, json={"data": [{"url": "https://controlled.invalid/image.png"}]})

    result = await run_trial(
        c, "next", "test", PriceRule(TokenPrices(30_000_000_000, 0)), httpx.MockTransport(reply)
    )
    assert result.ok and result.estimated_micros == 30000


@pytest.mark.parametrize(
    "fault", ["", "missing", "invalid", "cut", "wrong-model", "double", "error"]
)
async def test_trial_requires_consistent_stream_metering(fault: str) -> None:
    c = Channel(
        id=uuid.uuid4(), model_kind=ModelKind.LARGE_CHAT, base_url="https://controlled.invalid/v1"
    )

    def serve(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["stream_options"]["include_usage"]
        data = _trial(request).text.splitlines()[0][6:]
        frame = json.loads(data)
        usage = frame.pop("usage")
        if fault == "wrong-model":
            del frame["model"]
        if fault == "error":
            frame["error"] = {"message": "secret"}
        frames = [frame]
        if fault == "invalid":
            usage["total_tokens"] += 1
        if fault == "double":
            frames.append(
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
                }
            )
        if fault != "missing":
            frames.append({"choices": [], "usage": usage})
        stream = "".join("data: " + json.dumps(f) + "\n\n" for f in frames)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text=stream + ("" if fault == "cut" else "data: [DONE]\n\n"),
        )

    trial = await run_trial(
        c, "next", ROTATED, PriceRule(TokenPrices(1000000, 3000000)), httpx.MockTransport(serve)
    )
    assert trial.ok is (not fault)
    assert trial.estimated_micros == (None if fault else 52)
    assert "secret" not in trial.summary
