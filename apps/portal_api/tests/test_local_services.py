"""Local-only real service boundaries, independent storage and historical evidence."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from local_clearing import clearing
from local_nodes import Command, Nodes
from local_services import DiskVouchers
from pydantic import ValidationError

from portal_api import scaling
from portal_api.api import local_lab_routes as lab
from portal_api.payments.base import PaymentChannelError
from portal_api.payments.gateways import build_gateways
from portal_api.payments.local import LocalGateway
from portal_api.settings import Settings


@pytest.mark.parametrize("env", ["prod", "test", "dev"])
def test_private_merchant_cannot_be_enabled_outside_e2e(env: str) -> None:
    with pytest.raises(ValueError):
        build_gateways(Settings(env=env, local_clearing_socket="/tmp/unavailable"))


async def test_local_merchant_does_not_invent_receipts(tmp_path: Path) -> None:
    gateway = LocalGateway("x" * 32, str(tmp_path / "missing"))
    with pytest.raises(PaymentChannelError):
        await gateway.query("unavailable")
    with pytest.raises(PaymentChannelError):
        await gateway.refund("unknown", "retry", 5, 10)


async def test_private_merchant_persistence_and_idempotency(tmp_path: Path) -> None:
    file = tmp_path / "journal.sqlite"

    def connect() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=clearing(file, b"unused", 1234)),
            base_url="http://uds",
        )

    entry = dict(trade="payment", amount=120, delayed=True)
    async with connect() as client:
        assert (await client.post("/entry/capture", json=entry)).status_code == 409
        for action in ("order", "capture", "capture"):
            assert (await client.post("/entry/" + action, json=entry)).status_code == 200
        assert (await client.post("/entry/capture", json=entry | {"amount": 33})).status_code == 409
    async with connect() as client:
        assert (await client.get("/journal?trade=payment")).json()[0]["amount"] == 120
        refund = dict(trade="payment", amount=80, total=120, refund="first")
        for _ in range(2):
            assert (await client.post("/entry/refund", json=refund)).status_code == 200
        for delta in (dict(amount=79), dict(total=200), dict(refund="again")):
            assert (await client.post("/entry/refund", json=refund | delta)).status_code == 409
        assert (await client.get("/health")).json()["refunds"] == 1


async def test_red_receipt_requires_matching_original(tmp_path: Path) -> None:
    app = clearing(tmp_path / "ledger", b"unused", 1234)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://uds"
    ) as client:
        entry = dict(trade="invoice", amount=120)
        assert (await client.post("/entry/reverse", json=entry)).status_code == 409
        for action in ("issue", "reverse"):
            path = "/entry/" + action
            a = await client.post(path, json=entry)
            assert a.status_code == 200
            assert a.json() == (await client.post(path, json=entry)).json()
            assert (await client.post(path, json=entry | {"amount": 1})).status_code == 409
        assert (await client.get("/health")).json()["invoices"] == 2


async def test_private_node_drops_expired_keys_on_its_own(tmp_path: Path) -> None:
    nodes = Nodes(tmp_path, tmp_path)
    new = Command(action="new", marker="batch", node="a")
    assert (await nodes.perform(new))["valid"]
    original = nodes.keys[1]
    nodes.expires = 0
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=nodes.peer("a")), base_url="http://local"
    ) as client:
        res = await client.post(
            "/check",
            json=new.model_dump() | {"action": "run"},
            headers={"Authorization": "Bearer " + original},
        )
    assert res.status_code == 403
    assert not nodes.keys
    assert not (await nodes.perform(Command(action="status", marker="batch", node="a")))["valid"]


async def test_voucher_readable_after_restart(tmp_path: Path) -> None:
    folder = tmp_path / "archive"
    await DiskVouchers(folder).put("transfer/one", b"uploaded-voucher")
    store = DiskVouchers(folder)
    assert await store.get("transfer/one") == b"uploaded-voucher"
    assert await store.get("transfer/two") is None
    assert await store.delete(["transfer/one", "transfer/one"]) == 1


def test_no_custom_lab_destinations_or_tokens() -> None:
    for field in ("endpoint", "key", "proxy", "model", "user", "prompt", "allowance"):
        with pytest.raises(ValidationError):
            lab.Operation.model_validate({field: "external", "action": "new", "revision": 0})


async def test_approval_stale_and_cooldown_are_server_checks() -> None:
    now = datetime.now(UTC)
    s = lab.Exercise(
        phase="review", verified_until=now + timedelta(minutes=2), expires=now + timedelta(hours=1)
    )
    with pytest.raises(HTTPException) as exc:
        await lab.apply("", s, lab.Operation(revision=0, action="approve"), now, "user", "user")
    assert exc.value.status_code == 403
    expired, _ = await lab.apply(
        "",
        s,
        lab.Operation(revision=0, action="run"),
        now + timedelta(minutes=3),
        "user",
        "reviewer",
    )
    assert not expired.passed and expired.spent == 0 and expired.phase == "pending"
    s.phase = "cooling"
    s.spent = 2
    s.resume_at = now + timedelta(seconds=30)
    renew = lab.Operation(revision=0, action="renew")
    early, _ = await lab.apply("", s, renew, now, "user", "user")
    assert not early.passed and early.spent == 2
    next_round, owner = await lab.apply("", s, renew, s.resume_at, "user", "reviewer")
    assert next_round.phase == "pending" and not next_round.spent and owner == "reviewer"


async def test_missing_peer_or_bad_reply_quarantines_exercise() -> None:
    now = datetime.now(UTC)
    s = lab.Exercise(
        phase="active", verified_until=now + timedelta(minutes=1), expires=now + timedelta(hours=1)
    )
    op = lab.Operation(revision=1, action="run")
    result, _ = await lab.apply("", s, op, now, "owner", "owner")
    assert result.phase == "blocked" and result.tokens == 0 and not result.passed
    for action in ("run", "new", "renew", "verify", "approve", "switch"):
        if action == "new":
            with pytest.raises(HTTPException):
                await lab.apply(
                    "", result, lab.Operation(revision=2, action="new"), now, "owner", "owner"
                )
        else:
            denied, _ = await lab.apply(
                "",
                result,
                lab.Operation.model_validate(dict(action=action, revision=2)),
                now,
                "owner",
                "owner",
            )
            assert not denied.passed and denied.phase == "blocked"


def test_cluster_history_is_separate_from_live_status(tmp_path: Path) -> None:
    evidence = Path(__file__).resolve().parents[3] / "docs/verification/shuheng-19/scaling.json"
    data = json.loads(evidence.read_text())
    stamp = datetime.fromisoformat(data["observed_at"])
    view = scaling.summarize(data, stamp, stamp + timedelta(days=1))
    assert "过期" in view.status and view.drill
    assert min(s.ready for s in view.drill.samples) == 2
    assert max(s.ready for s in view.drill.samples) == 4
    data["drill"]["responders"][1] = [view.drill.removed]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(data))
    assert scaling.read(str(bad)).drill is None
