"""Adapter-only tests. The database lifecycle is covered by test_internal_models."""

import uuid
from pathlib import Path
from time import time_ns
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from portal_api.probes.receipts import PLANS
from portal_api.settings import Settings
from tools.e2e import live_lab as lab
from tools.e2e.live_lab import client
from tools.e2e.live_lab.bootstrap import check_root
from tools.e2e.live_lab.store import Run


def test_fixed_transport() -> None:
    assert PLANS["ark-1214"][1] == "deepseek-v4-1-flash-1214"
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
        model=PLANS["ark-1214"][1],
        endpoint="https://invalid.example",
    )
    with pytest.raises(ValueError, match="unregistered"):
        client.forward(row, "unused", {}, None)  # type: ignore[arg-type]


def test_receipt_validation() -> None:
    r: dict[str, Any] = dict(model=PLANS["ark-1214"][1], start=time_ns(), first=None)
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


def test_private_directory(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    check_root(tmp_path)
    tmp_path.chmod(0o755)
    with pytest.raises(PermissionError):
        check_root(tmp_path)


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


def test_no_production_adapter(tmp_path: Path) -> None:
    app = FastAPI()
    app.state.settings = Settings()
    with pytest.raises(ValueError):
        lab.mount_live(app, tmp_path, 8890)
    app.state.settings = Settings(env="e2e", internal_control_enabled=False)
    with pytest.raises(ValueError):
        lab.mount_live(app, tmp_path, 8890)


def test_offline_receipts_are_not_live_channels(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.e2e.plan_meter import plan_book

    book: dict[str, Any] = {"channels": {}}
    monkeypatch.setenv("E2E_PERSONAL_LAB", "/local")
    plan_book(book)
    assert not book["channels"]
    monkeypatch.delenv("E2E_PERSONAL_LAB")
    monkeypatch.setenv("E2E_WHITE_LABEL", "1")
    plan_book(book)
    assert not book["channels"]
    monkeypatch.delenv("E2E_WHITE_LABEL")
    plan_book(book)
    assert set(book["channels"]) == {"lab-" + a for a in PLANS}
