"""Local lab black-box ACL, lifecycle and metering. No network or real credentials."""

import asyncio
import uuid
from pathlib import Path
from time import time_ns
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import ValidationError

from tools.e2e import live_lab as lab
from tools.e2e.live_lab import client, ledger
from tools.e2e.live_lab.store import (
    Channel,
    Listing,
    Route,
    Run,
    Store,
    configure,
    initial,
    private,
    resolve,
)

MODEL = "ark-1214"


def command(**updates: Any) -> Run:
    data = dict(id=uuid.uuid4().hex, target=MODEL, action="test", prompt="sum([1, 2])", revision=1)
    return Run.model_validate(data | updates)


def test_lifecycle_and_pinned_target() -> None:
    c = initial()
    a = command()
    probe = resolve(c, a)
    assert probe["model"] == "deepseek-v4-1-flash-1214"
    play = command(action="play", target="exp/" + MODEL)
    with pytest.raises(HTTPException):
        resolve(c, play)
    listing = Listing(
        revision=1,
        target=MODEL,
        title="代码助手",
        listed=True,
        limit=512,
        inputRate=750000,
        outputRate=1750000,
    )
    with pytest.raises(HTTPException):
        configure(c, listing)
    c["models"][MODEL]["checked"] = time_ns()
    configure(c, listing)
    with pytest.raises(HTTPException):
        resolve(c, play)
    assert resolve(c, play.model_copy(update={"revision": 2}))["limit"] == 512
    with pytest.raises(HTTPException):
        configure(c, Route(target=play.target, revision=2, alias="unlisted", enabled=True))
    configure(c, Route(target="exp/ark-glm", revision=2, alias=MODEL, enabled=True))
    assert resolve(c, command(action="play", target="exp/ark-glm", revision=3))["alias"] == MODEL
    configure(c, Channel(target="ARK", enabled=False, revision=3, rpm=3, timeout=30))
    for cmd in (play, a):
        with pytest.raises(HTTPException):
            resolve(c, cmd.model_copy(update={"revision": 4}))
    with pytest.raises(ValidationError):
        command(base_url="https://invalid.example")
    with pytest.raises(HTTPException):
        resolve(initial(), command(target="unknown"))


def test_receipt_validation_and_rounding() -> None:
    r = resolve(initial(), command())
    r.update(start=time_ns(), inputRate=500000, outputRate=1500000)
    usage = dict(
        prompt_tokens=3,
        completion_tokens=5,
        total_tokens=8,
        prompt_tokens_details={"cached_tokens": 2},
        completion_tokens_details={"reasoning_tokens": 3},
    )
    frame = dict(
        model=r["model"],
        usage=usage,
        choices=[{"delta": {"content": "3"}, "finish_reason": "stop"}],
    )
    assert client.observe(r, frame) == "3"
    ledger.meter(r)
    assert r["tokens"]["input_tokens"] == 1 and r["tokens"]["output_tokens"] == 2
    assert r["amount"] == 9 and r["verified"]
    with pytest.raises(ValueError):
        client.observe(r, dict(frame, usage=dict(usage, total_tokens=9)))
    with pytest.raises(ValueError):
        client.observe(r, dict(frame, model="other"))
    assert r["error"] == "version"
    empty = resolve(initial(), command())
    ledger.meter(empty)
    assert empty["amount"] is None


def test_private_state_and_duplicate_guard(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    store = Store(tmp_path)
    r = resolve(store.state(), command())
    r.update(start=time_ns())
    store.begin(r, 1)
    for row, code in ((r, 409), (dict(r, id="a" * 32), 429)):
        with pytest.raises(HTTPException) as exc:
            store.begin(row, 1)
        assert exc.value.status_code == code
    assert Store(tmp_path).history()[0]["error"] == "interrupted"
    f = tmp_path / "owner"
    f.write_text("owner")
    f.chmod(0o644)
    with pytest.raises(PermissionError):
        private(f)


def test_one_prompt_only() -> None:
    body: dict[str, Any] = {
        "model": "exp/test",
        "stream": True,
        "messages": [{"role": "user", "content": "code"}],
    }
    assert client.matches(body, "exp/test", "code")
    assert not client.matches(body, "exp/test", "changed")
    assert not client.matches(body, "exp/another", "code")
    assert not client.matches(dict(body, messages=body["messages"] * 2), "exp/test", "code")


async def test_loopback_only_and_no_raw_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from portal_api.api import deps
    from portal_api.auth import Principal

    await asyncio.to_thread(tmp_path.chmod, 0o700)
    binary = tmp_path / "node_modules/opencode-darwin-arm64/bin/opencode"
    await asyncio.to_thread(binary.parent.mkdir, parents=True)
    binary.touch()
    owner = tmp_path / "owner"
    owner.write_text("a" * 43)
    owner.chmod(0o600)
    monkeypatch.setattr(lab, "credential", lambda provider: "unused")
    app = FastAPI()
    app.state.settings = SimpleNamespace(env="prod", internal_control_enabled=True)
    with pytest.raises(ValueError):
        lab.mount_live(app, tmp_path, 8890)
    app.state.settings.env = "e2e"
    lab.mount_live(app, tmp_path, 8890)
    app.state.live_identity = {}

    async def allow(*args: Any) -> None:
        pass

    calls = []

    def execute(*args: Any) -> str:
        calls.append(1)
        row = args[-1]
        row.update(
            verified=True,
            http=200,
            finish="stop",
            tokens={"input_tokens": 2, "output_tokens": 1},
            prompt=2,
            completion=1,
        )
        return "answer-only"

    async def active(*args: Any) -> bool:
        return True

    monkeypatch.setattr(lab, "active", active)
    monkeypatch.setattr(lab, "execute", execute)
    monkeypatch.setattr(lab, "require", allow)
    monkeypatch.setattr(lab, "_access", allow)

    async def project(*args: Any) -> str:
        return "b" * 32

    monkeypatch.setattr(lab, "project", project)
    app.dependency_overrides[deps.current_principal] = lambda: Principal(
        subject=lab.ADMIN, realm="staff", platform_roles=frozenset()
    )
    app.dependency_overrides[deps.get_session] = lambda: None
    base = "http://localhost:8890"
    url = "/demo/internal"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as http:
        assert (await http.get(url)).status_code == 403
        http.headers["X-Lab-Owner"] = "a" * 43
        assert (await http.get(url, headers={"Host": "external.example"})).status_code == 403
        assert (await http.get(url)).status_code == 200
        cmd = command().model_dump()
        assert (await http.post(url + "/run", json=cmd)).status_code == 403
        http.headers["Origin"] = base
        resp = await http.post(url + "/run", json=cmd)
        assert resp.json()["reply"] == "answer-only"
        assert (await http.post(url + "/run", json=cmd)).status_code == 409
        assert calls == [1]
        history = await http.get(url)
        assert all(s not in history.text for s in ("answer-only", "unused", cmd["prompt"]))
        assert history.json()["history"][0]["amount"] == 5
