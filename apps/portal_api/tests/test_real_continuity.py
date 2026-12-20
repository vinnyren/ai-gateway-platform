"""实机演练中不能靠正常点击触发的边界。"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from portal_api import restore_report
from portal_api.routing_policy import RouteDeployment, RoutingPolicy
from portal_api.settings import HostedArtifact, match_hosted


def test_group_alias_requires_approved_chain() -> None:
    ds = [
        RouteDeployment.model_validate(
            dict(
                name="host-" + m,
                model=m,
                provider="openai",
                kind="small_chat",
                order=i,
                weight=1,
                rpm=None,
                tpm=None,
                context=None,
                ready=True,
                cooldown=False,
            )
        )
        for i, m in enumerate(("east", "west"), 1)
    ]
    spec = dict(
        groups=[dict(name="cluster", strategy="priority", members=["east", "west"])],
        fallback=[dict(kind="fallbacks", source="east", targets=["west"])],
        admission=dict(chat_aliases={"cluster": "east"}),
    )
    policy = RoutingPolicy.model_validate(spec)
    policy.check(ds)
    assert policy.native()["routing_strategy_args"]["gw_limits"]["chat_aliases"] == {
        "cluster": "east"
    }
    for alias, target in (("cluster", "west"), ("missing", "east"), ("cluster", "exp/internal")):
        with pytest.raises(ValueError, match="首选模型"):
            RoutingPolicy.model_validate(
                {**spec, "admission": {"chat_aliases": {alias: target}}}
            ).check(ds)
    with pytest.raises(ValueError, match="常规降级链"):
        RoutingPolicy.model_validate({**spec, "fallback": []}).check(ds)


def test_exact_local_attestation() -> None:
    host = HostedArtifact(
        base_url="http://host.docker.internal:58808/v1", model="verified", digest="b" * 64
    )
    assert match_hosted((host,), host.base_url, host.model) == host
    assert match_hosted((host,), host.base_url, "other") is None
    assert match_hosted((host,), host.base_url + "/unlisted", host.model) is None
    assert match_hosted((), host.base_url, host.model) is None


@pytest.mark.parametrize(
    "wrong",
    [
        {"after": 4},
        {"difference": -1},
        {"accounts_consistent": False},
        {"entries": 5},
        {"matched_rows": False},
        {"usage_rows": 0},
    ],
)
def test_report_checks_more_than_counts(tmp_path: Path, wrong: dict[str, object]) -> None:
    evidence = dict(
        at=datetime.now(UTC).isoformat(),
        target="logical_snapshot",
        engine="PostgreSQL 16",
        seconds=1,
        backup_verified=True,
        before=3,
        after=3,
        entries=6,
        difference=0,
        usage_rows=1,
        accounts_consistent=True,
        matched_rows=True,
    )
    file = tmp_path / "result.json"
    file.write_text(json.dumps(evidence))
    assert restore_report.read(str(file)).status == "通过"
    file.write_text(json.dumps({**evidence, **wrong}))
    assert restore_report.read(str(file)).status == "未通过"


@pytest.mark.parametrize("missing", ["replayed", "promotion_ms", "writable"])
def test_physical_requires_replay_and_write(missing: str) -> None:
    data = dict(
        at=datetime.now(UTC),
        target="physical_standby",
        engine="PostgreSQL 16",
        seconds=2,
        backup_verified=True,
        before=3,
        after=3,
        entries=6,
        difference=0,
        usage_rows=3,
        accounts_consistent=True,
        matched_rows=True,
        replayed=True,
        promotion_ms=720,
        writable=True,
    )
    assert restore_report.Drill.model_validate(data).verified()
    data.pop(missing)
    assert not restore_report.Drill.model_validate(data).verified()


def test_calendar_is_task_local_and_only_applies_to_billing() -> None:
    from portal_api import billing_clock, credit

    mark = datetime(2100, 1, 31, 16, tzinfo=UTC)
    saved = billing_clock.as_of.set(mark)
    try:
        assert credit.today_bj().isoformat() == "2100-02-01"
        assert datetime.now(UTC).year != 2100
    finally:
        billing_clock.as_of.reset(saved)
    assert billing_clock.as_of.get() is None


def test_coupled_cutover_fails_closed() -> None:
    file = (
        Path(__file__).resolve().parents[3]
        / "docs/verification/shuheng-external-10/ledger-restore.json"
    )
    drill = restore_report.Drill.model_validate_json(file.read_bytes())
    assert drill.verified() and drill.continuity and drill.gateway
    c = drill.continuity
    for field in (
        "standby_db_readonly",
        "standby_queue_readonly",
        "primary_stopped",
        "isolated",
        "price_digest_matched",
        "same_token",
    ):
        assert not c.model_copy(update={field: False}).verified()
    for field in ("decrypted_and_matched", "price_after", "settled_calls"):
        assert not c.model_copy(update={field: getattr(c, field) + 1}).verified()
    for field in ("primary", "secondary", "repeated"):
        g = drill.gateway.model_copy(update={field: 503})
        assert not drill.model_copy(update={"gateway": g}).verified()
        assert not drill.model_copy(update={"gateway": g, "continuity": None}).verified()
    assert not drill.model_copy(update={"gateway": None}).verified()
    assert not drill.model_copy(update={"target": "logical_snapshot"}).verified()
    stream = c.streams["usage_events"]
    for edit in ({"pending": 1}, {"lag": 1}, {"restored": "0-0"}):
        changed = {**c.streams, "usage_events": stream.model_copy(update=edit)}
        assert not c.model_copy(update={"streams": changed}).verified()
    del c.streams["request_traces"]
    assert not drill.verified()
