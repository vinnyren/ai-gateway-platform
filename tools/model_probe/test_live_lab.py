"""Adapter-only tests. The database lifecycle is covered by test_internal_models."""

import uuid
from pathlib import Path
from time import time_ns
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from portal_api import personal as lab
from portal_api.personal import client
from portal_api.personal.store import Run


def test_fixed_transport() -> None:
    with pytest.raises(ValidationError):
        Run.model_validate(
            dict(
                id=uuid.uuid4().hex,
                target="exp/ark-1214",
                action="play",
                prompt="sum([1, 2])",
                revision=1,
                base_url="https://invalid.example",
            )
        )
    row = dict(
        alias="ark-1214",
        provider="ARK",
        model="vendor-chat-v2",
        endpoint="http://invalid.example",
    )
    with pytest.raises(ValueError, match="HTTPS"):
        client.forward(row, "unused", {}, None)  # type: ignore[arg-type]


def test_receipt_validation() -> None:
    r: dict[str, Any] = dict(model="vendor-chat-v2", start=time_ns(), first=None)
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
    assert r["tokens"]["input_tokens"] == 1 and r["tokens"]["output_tokens"] == 2
    assert r["verified"]
    with pytest.raises(ValueError):
        client.observe(r, dict(frame, usage=dict(usage, total_tokens=999)))
    with pytest.raises(ValueError):
        client.observe(r, dict(frame, model="other"))
    assert r["error"] == "version"


def test_private_origin(tmp_path: Path) -> None:
    binary = tmp_path / "cli"
    binary.touch()
    with pytest.raises(ValueError):
        lab.mount(FastAPI(), str(binary), "http://outside.example:8080")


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


def test_missing_cli(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        lab.mount(FastAPI(), str(tmp_path / "missing"), "http://localhost:8000")


def test_offline_receipts_are_not_live_channels(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.e2e.plan_meter import plan_book

    book: dict[str, Any] = {"channels": {}}
    file = str(Path(__file__).resolve().parents[2] / "docs/verification/model-1214-live.jsonl")
    monkeypatch.setenv("E2E_DATA_DIR", "/local")
    plan_book(book, file)
    assert not book["channels"]
    monkeypatch.delenv("E2E_DATA_DIR")
    monkeypatch.setenv("E2E_WHITE_LABEL", "1")
    plan_book(book, file)
    assert not book["channels"]
    monkeypatch.delenv("E2E_WHITE_LABEL")
    plan_book(book)
    assert not book["channels"]
    plan_book(book, file)
    assert len(book["channels"]) == 4


@pytest.mark.parametrize(
    "base",
    [
        "http://example.org",
        "https://127.0.0.1",
        "https://[::1]",
        "https://user:pw@provider.org",
        "https://api.example.org:9090",
        "https://api.example.org/../admin",
        "https://test.localhost",
        "https://example.org/chat/completions",
        "https://example.org?key=secret",
        "https://example.org#foo",
        "https://example.org/%2f%2f",
    ],
)
def test_endpoint_rejects_unsafe_bases(base: str) -> None:
    from portal_api.personal_endpoint import hostname

    with pytest.raises(ValueError):
        hostname(base)


def test_pin_fresh_public_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    from portal_api import personal_endpoint

    ips = ["1.1.1.1"]
    monkeypatch.setattr(
        personal_endpoint.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(2, 1, 6, "", (ip, 443)) for ip in ips],
    )
    base = "https://new.example.org/plan/v3"
    url, host = personal_endpoint.destination(base)
    assert host == "new.example.org"
    assert str(url) == "https://1.1.1.1/plan/v3/chat/completions"
    for address in ("127.0.0.1", "192.168.1.1", "169.254.169.254", "::1", "224.0.0.1"):
        ips[:] = ["1.1.1.1", address]
        with pytest.raises(ValueError):
            personal_endpoint.destination(base)


@pytest.mark.parametrize("alias", ["v", "a" * 53])
def test_all_valid_route_lengths(alias: str) -> None:
    run = Run(id=uuid.uuid4().hex, target=alias, action="test", prompt="x", revision=1)
    play = Run(id=uuid.uuid4().hex, target=f"exp/{alias}", action="play", prompt="x", revision=1)
    assert play.target == "exp/" + run.target
