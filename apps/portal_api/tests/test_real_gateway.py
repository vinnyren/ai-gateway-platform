"""Persistent demo must use the same inference proxy as its management plane."""

import hashlib
import runpy
from pathlib import Path

import demo_gateway
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from portal_api import channels
from portal_api.settings import Settings


def test_pinned_reranker_restart_never_replaces_approved_program(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[3] / "deploy/litellm/start_local.py"
    resolve = runpy.run_path(str(script))["vector_binary"]
    binary = tmp_path / "zh-embedding"
    source = tmp_path / "absent.swift"
    binary.write_bytes(b"reviewed")
    binary.chmod(0o700)
    pin = tmp_path / "media/rerank.sha256"
    pin.parent.mkdir()
    pin.write_text(hashlib.sha256(binary.read_bytes()).hexdigest())
    assert resolve(tmp_path, source) == binary
    binary.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="记录不符"):
        resolve(tmp_path, source)
    binary.unlink()
    with pytest.raises(RuntimeError, match="缺失"):
        resolve(tmp_path, source)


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


async def test_persistent_gateway_supports_batch_tools_and_attribution() -> None:
    app = FastAPI()
    app.state.settings = Settings(env="e2e", litellm_master_key=SecretStr("sk-" + "m" * 36))
    demo_gateway.mount(app)
    seen = []

    async def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        assert req.headers["x-shuheng-customer-team-id"] == "alpha"
        assert "cookie" not in req.headers and "x-admin" not in req.headers
        expected = (
            {"model": "org/model", "max_tokens": "12"}
            if req.url.path.endswith(("batches", "submit"))
            else {}
        )
        assert dict(req.url.params) == expected
        return httpx.Response(
            200, headers={"x-shuheng-attempts": "1", "x-shuheng-internal": "redacted"}
        )

    prefix = "/v1/shuheng/"
    uid = "9e763452-05d1-4913-8a59-97cdc1181b42"
    valid = {
        "agent": "POST",
        "mcp": "POST",
        "a2a/org/model/message/send": "POST",
        "batches": "POST",
        "batches/files": "POST",
        f"batches/files/{uid}/submit": "POST",
        f"batches/{uid}": "GET",
        f"batches/{uid}/cancel": "POST",
        f"batches/{uid}/results": "GET",
    }
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://proxy") as proxy,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://portal") as user,
    ):
        app.state.inference_client = proxy
        user.headers["x-shuheng-customer-team-id"] = "alpha"
        for path, method in valid.items():
            params = {"model": "org/model", "max_tokens": "12", "other": "drop"}
            res = await user.request(method, prefix + path, params=params)
            assert res.status_code == 200, path
            assert res.headers["x-shuheng-attempts"] == "1"
            assert "x-shuheng-internal" not in res.headers
            opposite = "POST" if method == "GET" else "GET"
            assert (await user.request(opposite, prefix + path)).status_code == 404
        for invalid in (
            "batches/other",
            "batches/files/abc/submit",
            "a2a/./key/generate",
            "agent/other",
        ):
            assert (await user.post(prefix + invalid)).status_code == 404
        assert (await user.post("/v2/shuheng/mcp")).status_code == 404
        assert (await user.post(prefix + "batches?model=a&model=b")).status_code == 400
        assert (
            await user.post(
                prefix + "mcp",
                headers=[
                    ("x-shuheng-customer-member-id", "a"),
                    ("x-shuheng-customer-member-id", "b"),
                ],
            )
        ).status_code == 400
        assert len(seen) == len(valid)


async def test_persistent_demo_dispatch_is_strictly_local(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta
    from unittest.mock import AsyncMock

    import demo_tasks
    from sqlalchemy import text

    from portal_api import maintenance
    from portal_api.db import make_engine

    settings = Settings(env="e2e")
    poll = AsyncMock(return_value=0)
    alert = AsyncMock(return_value=0)
    monkeypatch.setattr(maintenance, "poll_payments", poll)
    monkeypatch.setattr(maintenance, "notify_alerts_task", alert)
    engine = make_engine(database_url)
    try:
        for overrides in (
            {},
            {"local_clearing_socket": "test.sock", "alipay_app_id": "merchant"},
            {"local_clearing_socket": "test.sock", "wechat_mchid": "merchant"},
            {"local_clearing_socket": "test.sock", "env": "production"},
        ):
            with pytest.raises(RuntimeError, match="仅允许独立沙箱收付"):
                await demo_tasks.due(
                    engine, settings.model_copy(update=overrides), "poll-payments", timedelta()
                )
        poll.assert_not_awaited()
        async with engine.connect() as db:
            assert (
                await db.scalar(
                    text("SELECT exit_code FROM maintenance_run WHERE task='poll-payments'")
                )
                != 0
            )
        local = settings.model_copy(update={"local_clearing_socket": "test.sock"})
        for _ in range(2):
            await demo_tasks.due(engine, local, "notify-alerts", timedelta(minutes=5))
        alert.assert_awaited_once_with(local, queue_external=False)
        await demo_tasks.due(engine, local, "poll-payments", timedelta())
        poll.assert_awaited_once_with(local)
    finally:
        await engine.dispose()


async def test_test_cache_is_isolated_and_readiness_retry_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import harness
    from redis.exceptions import TimeoutError as RedisTimeout

    client = AsyncMock()
    monkeypatch.setattr(harness, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    await harness.prepare_cache(client, tmp_path)
    from unittest.mock import MagicMock

    owner = client.set.await_args.args[1]
    client.set.return_value = None
    client.get.return_value = owner
    await harness.prepare_cache(client, tmp_path)
    with pytest.raises(RuntimeError, match="其他持久实例"):
        await harness.prepare_cache(client, tmp_path / "another")
    client.pipeline.assert_not_called()
    pipe = MagicMock()
    pipe.__aenter__.return_value = pipe
    client.pipeline = MagicMock(return_value=pipe)
    pipe.watch = AsyncMock()
    pipe.exists = AsyncMock(return_value=True)
    pipe.execute = AsyncMock()
    with pytest.raises(RuntimeError, match="拒绝重置"):
        await harness.prepare_cache(client, None)
    pipe.flushdb.assert_not_called()
    pipe.exists.return_value = False
    pipe.execute.side_effect = [RedisTimeout(), True]
    await harness.prepare_cache(client, None)
    pipe.flushdb.assert_called_with(asynchronous=True)
    assert pipe.execute.await_count == 2
    pipe.execute.reset_mock()
    pipe.execute.side_effect = RedisTimeout()
    with pytest.raises(RedisTimeout):
        await harness.prepare_cache(client, None)
    assert pipe.execute.await_count == 3
