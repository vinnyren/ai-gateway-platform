"""Persistent demo must use the same inference proxy as its management plane."""

import hashlib
from pathlib import Path

import demo_gateway
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from portal_api import channels
from portal_api.settings import Settings


def test_bootstrap_is_private_and_loopback_only(tmp_path: Path) -> None:
    config = tmp_path / "deployment.env"
    key = "sk-" + "x" * 40
    config.write_text("LITELLM_MASTER_KEY=" + key)
    config.chmod(0o600)
    origin = "http://127.0.0.1:4000"
    assert demo_gateway.credentials(origin + "/", config) == (origin, key)
    for bad in (
        "",
        origin + "/admin",
        origin + "?p",
        "http://remote:4000",
        "http://u@localhost:80",
    ):
        with pytest.raises(ValueError):
            demo_gateway.credentials(bad, config)
    config.chmod(0o644)
    with pytest.raises(ValueError):
        demo_gateway.credentials(origin, config)
    config.chmod(0o600)
    config.write_text("LITELLM_MASTER_KEY=bad")
    with pytest.raises(ValueError):
        demo_gateway.credentials(origin, config)


def test_artifact_requires_verified_bytes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "weights"
    path.write_bytes(b"version-one")
    monkeypatch.setenv("E2E_WEIGHT_FILE", str(path))
    monkeypatch.setenv("E2E_WEIGHT_ALIAS", "arbitrary-local-name")
    monkeypatch.setenv("E2E_WEIGHT_PORT", "9900")
    monkeypatch.setenv("E2E_WEIGHT_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    record = demo_gateway.artifact()
    assert record and record.model == "arbitrary-local-name"
    assert record.base_url == "http://host.docker.internal:9900/v1"
    path.write_bytes(b"different bytes")
    with pytest.raises(ValueError, match="不符"):
        demo_gateway.artifact()
    monkeypatch.setenv("E2E_WEIGHT_ALIAS", "exp/private")
    with pytest.raises(ValueError, match="无效"):
        demo_gateway.artifact()


def test_reject_placeholder_when_deploying() -> None:
    for url in ("https://demo.invalid/v1", "http://SAMPLE.Invalid.:4000", "http://invalid"):
        with pytest.raises(channels.ChannelError):
            channels.check_deployable_url(url)
    channels.check_deployable_url("https://valid.example.org/v1")
    channels.check_deployable_url(None)


async def test_inference_is_scoped_and_has_no_synthetic_fallback() -> None:
    master = "sk-" + "y" * 40
    app = FastAPI()
    app.state.settings = Settings(env="e2e", litellm_master_key=SecretStr(master))
    assert not app.state.settings.simulated_gateway
    demo_gateway.mount(app)
    seen = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        assert request.url.host == "proxy"
        assert not request.url.query
        assert not ({"cookie", "x-forwarded-for", "x-admin"} & set(request.headers))
        if request.method == "GET":
            raise httpx.ConnectError("unavailable")
        assert request.headers["authorization"] == "Bearer customer"
        assert await request.aread() == b"body"
        return httpx.Response(
            200,
            headers={"X-Request-Id": "call-1", "X-Secret": "hidden", "Set-Cookie": "ignore=1"},
            content=b"data: first\n\ndata: [DONE]\n\n",
        )

    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(upstream), base_url="http://proxy"
        ) as proxy,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://portal") as user,
    ):
        app.state.inference_client = proxy
        path = "/v1/chat/completions"
        for invalid in ("/v1/key/generate", "/v2/model/new", "/v1/models", "/e2e/call"):
            assert (await user.post(invalid)).status_code == 404
        assert (await user.get(path)).status_code == 404
        for headers in (
            [("authorization", "Bearer " + master)],
            [("x-api-key", master)],
            [("authorization", "Bearer first"), ("Authorization", "Bearer second")],
        ):
            assert (await user.post(path, headers=headers)).status_code == 403
        assert seen == []
        response = await user.post(
            path + "?ignored=value",
            content=b"body",
            headers={
                "Authorization": "Bearer customer",
                "cookie": "portal=private",
                "x-admin": "x",
            },
        )
        assert response.status_code == 200
        assert response.content.endswith(b"[DONE]\n\n")
        assert response.headers["x-request-id"] == "call-1"
        assert response.headers["cache-control"] == "no-store"
        assert "x-secret" not in response.headers and "set-cookie" not in response.headers
        assert (await user.get("/v1/models")).status_code == 503
        assert seen == [path, "/v1/models"]


def test_capacity_is_measured_and_never_inferred() -> None:
    from portal_api.supplier import capacity

    raw = "llamacpp:requests_processing 1\nllamacpp:requests_deferred 0\n"
    sample = capacity(raw, "local")
    assert sample.concurrent == 1 and sample.queued == 0
    assert sample.remaining is None and sample.balance_micros is None
    assert capacity("llamacpp:requests_processing 2\n", "local").queued is None
    for invalid in (raw + raw, "llamacpp:requests_processing -1\n", "other 5\n"):
        with pytest.raises(ValueError):
            capacity(invalid, "local")


async def test_capacity_requires_bound_credential() -> None:
    from portal_api.supplier import local_capacity

    with pytest.raises(ValueError, match="登记"):
        await local_capacity(9999, "alias", None)
