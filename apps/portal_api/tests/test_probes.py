import uuid
from collections import Counter
from datetime import datetime, timedelta

import httpx
import pytest
from portal_fakes import FakeIdP
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.plans import BILLING_TZ
from portal_api import audit
from portal_api.probe_schedule import schedule
from portal_api.probes.banks import ProbeTrace, calibrate, questions, score
from portal_api.probes.gateway import Scenario, collect, simulator
from portal_api.probes.templates import templates

ROOT = "/api/v1/integrations/probes"
MODEL = "example"
VERSION = "model-v1"


def _sample(channel_id: str, scenario: Scenario = "normal", version: str = VERSION) -> ProbeTrace:
    return collect(
        simulator(scenario), uuid.UUID(channel_id), MODEL, version, datetime.now(BILLING_TZ), "full"
    )


def test_rotation_calibration_and_each_bank() -> None:
    left, right = questions("2026-12"), questions("2027-01")
    assert Counter(q.bank for q in left) == {"F": 50, "C": 200, "S": 100, "R": 20, "E": 160}
    assert [q for q in left if q.bank != "E"] == [q for q in right if q.bank != "E"]
    assert not {q.prompt for q in left if q.bank == "E"} & {
        q.prompt for q in right if q.bank == "E"
    }
    assert Counter(q.difficulty for q in left if q.bank == "C") == {
        "easy": 80,
        "medium": 80,
        "hard": 40,
    }
    key = str(uuid.uuid4())
    base, positive, bad = _sample(key), _sample(key), _sample(key, "degraded")
    reference, calibration = calibrate(base, positive, bad)
    assert reference.attempted == 530
    assert calibration.negative == {"F": 0, "C": 50, "S": 54.75, "R": 50, "E": 50, "hard": 50}
    assert score(positive, base, "full", calibration).verdict == "pass"
    failed = score(bad, base, "full", calibration)
    assert failed.verdict == "warning" and "难题回归" in failed.reasons
    assert len(failed.reasons) == 6
    assert score(_sample(key, "mixed"), base, "full", calibration).reasons == ["R 库低于校准线"]
    assert score(_sample(key, "slow"), base, "full", calibration).reasons == [
        "首字延迟偏高",
        "吞吐偏低",
    ]
    with pytest.raises(ValueError):
        calibrate(base, positive, positive)
    with pytest.raises(ValueError, match="没有多数答案"):
        calibrate(_sample(key, "mixed"), positive, bad)
    short = positive.model_copy(update={"samples": positive.samples[:-1]})
    assert score(short, base, "full", calibration).verdict == "inconclusive"
    with pytest.raises(ValueError):
        ProbeTrace.model_validate(positive.model_dump() | {"samples": positive.samples[:1] * 2})


@pytest.fixture
def headers(idp: FakeIdP) -> dict[str, str]:
    return idp.headers("admin", ["platform_admin"])


async def _create(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    name: str,
    version: str = VERSION,
    provider: str = "openai",
) -> str:
    r = await client.post(
        "/api/v1/channels",
        headers=headers,
        json={
            "name": name,
            "model": MODEL,
            "compliance_level": "official",
            "provider": provider,
            "upstream_model": version,
        },
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def test_version_upgrade_quota_retest_and_permissions(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    channel_id = await _create(client, headers, "target")
    path = f"{ROOT}/{channel_id}"
    ops = idp.headers("ops", ["operations"])
    assert (await client.get(path, headers=ops)).status_code == 403
    assert (await client.get(path + "/dataset", headers=ops)).status_code == 403
    assert (
        await client.post(path + "/profiles", headers=ops, json={"revision": 0, "note": "x"})
    ).status_code == 403
    dataset = (await client.get(path + "/dataset", headers=headers)).json()
    assert len(dataset["items"]) == 530 and "expected" not in dataset["items"][0]
    files = templates(dataset, uuid.uuid4(), uuid.uuid4(), "small-v1")
    assert len(files["daily"]["samples"]) == 70
    assert len(files["reference"]["baseline"]["samples"]) == 530
    with pytest.raises(ValueError):
        ProbeTrace.model_validate(files["full"])
    initial = {"revision": 0, "note": "建档"}
    profile = (await client.post(path + "/profiles", headers=headers, json=initial)).json()
    assert isinstance(profile, int), profile
    assert (await client.post(path + "/profiles", headers=headers, json=initial)).status_code == 409

    async def post(action: str, revision: int, **kwargs: object) -> int:
        r = await client.post(
            path + "/" + action,
            headers=headers,
            json={"revision": revision, "note": action, **kwargs},
        )
        assert r.status_code == 201, r.text
        return int(r.json())

    failed = await post("runs", profile, scenario="quota")
    board = (await client.get(path, headers=headers)).json()
    assert board["pending"] == [failed]
    measured = board["history"][0]["measurement"]
    assert measured["verdict"] == "inconclusive" and measured["attempted"] == 1
    assert "额度耗尽或限流" in measured["reasons"]
    assert measured["banks"][0]["score"] is None
    assert (
        await client.post(
            path + "/runs",
            headers=headers,
            json={
                "revision": failed,
                "note": "跳过复核",
                "retest_of": failed,
                "scenario": "normal",
            },
        )
    ).status_code == 409
    review = await post("reviews", failed, run_id=failed)
    mismatch = await post("runs", review, retest_of=failed, scenario="mismatch")
    board = (await client.get(path, headers=headers)).json()
    assert board["pending"] == [mismatch]
    assert "回报型号不一致" in board["history"][0]["measurement"]["reasons"]
    checked = await post("reviews", mismatch, run_id=mismatch)
    recovery = await post("runs", checked, retest_of=mismatch, scenario="normal")
    board = (await client.get(path, headers=headers)).json()
    assert not board["pending"] and not board["reviewed"]
    assert board["admission"] == "sandbox"
    assert board["history"][0]["measurement"]["verdict"] == "pass"
    assert board["history"][0]["run_id"] == mismatch
    assert (await client.get(f"{ROOT}/evidence/{mismatch}", headers=ops)).status_code == 403
    evidence = (await client.get(f"{ROOT}/evidence/{mismatch}", headers=headers)).json()
    assert evidence["data"]["evidence"]["samples"][0]["upstream"] == "unexpected-v2"
    assert evidence["data"]["tag"] == "probe"
    assert (
        await client.patch(
            f"/api/v1/channels/{channel_id}",
            headers=headers,
            json={"upstream_model": "model-v2", "note": "版本升级"},
        )
    ).status_code == 200
    assert (await client.get(path, headers=headers)).json()["profile"] is None
    assert (
        await client.post(
            path + "/runs",
            headers=headers,
            json={"revision": recovery, "note": "过期", "scenario": "normal"},
        )
    ).status_code == 409
    await post("profiles", recovery)
    board = (await client.get(path, headers=headers)).json()
    assert board["profile"]["version"] == "model-v2" and board["history"][-1]["version"] == VERSION
    async with sessionmaker() as session:
        assert (await audit.verify_chain(session)).ok


async def test_scheduled_scope_rotation_and_replay(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    target = await _create(client, headers, "stable")
    path = f"{ROOT}/{target}"
    await client.post(path + "/profiles", headers=headers, json={"revision": 0, "note": "演练"})
    start = datetime.now(BILLING_TZ).replace(day=1)
    monday = start + timedelta(days=(7 - start.weekday()) % 7)
    for at in (monday, monday, monday + timedelta(days=1)):
        assert await schedule(sessionmaker, at) == 0
    board = (await client.get(path, headers=headers)).json()
    assert [e["trigger"] for e in board["history"]] == ["daily", "weekly", "manual"]
    assert [e["measurement"]["attempted"] for e in board["history"][:2]] == [70, 530]
    assert await schedule(sessionmaker, start + timedelta(days=32)) == 0
    board = (await client.get(path, headers=headers)).json()
    assert board["history"][1]["trigger"] == "rotation"
    assert board["history"][1]["dataset"] != board["history"][-1]["dataset"]


async def test_authorized_import_requires_independent_source_and_new_evidence(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    target = await _create(client, headers, "target")
    direct = await _create(client, headers, "direct", provider="deepseek")
    control = await _create(client, headers, "small", version="small-v1")
    path = f"{ROOT}/{target}"
    body = {"revision": 0, "note": "授权样本"}
    evidence = {
        "baseline": _sample(target).model_dump(mode="json"),
        "positive": _sample(direct).model_dump(mode="json"),
        "negative": _sample(control, "degraded", "small-v1").model_dump(mode="json"),
    }
    assert (
        await client.post(path + "/profiles", headers=headers, json=body | {"evidence": evidence})
    ).status_code == 422
    duplicate = await _create(client, headers, "same-endpoint")
    evidence["baseline"] = _sample(duplicate).model_dump(mode="json")
    evidence["positive"] = _sample(duplicate).model_dump(mode="json")
    assert (
        await client.post(path + "/profiles", headers=headers, json=body | {"evidence": evidence})
    ).status_code == 422
    evidence["baseline"] = _sample(direct).model_dump(mode="json")
    evidence["positive"] = _sample(direct).model_dump(mode="json")
    r = await client.post(path + "/profiles", headers=headers, json=body | {"evidence": evidence})
    assert r.status_code == 201, r.text
    assert (
        await client.post(
            path + "/runs",
            headers=headers,
            json=body | {"revision": r.json(), "scenario": "normal"},
        )
    ).status_code == 422
    assert await schedule(sessionmaker, datetime.now(BILLING_TZ)) == 0
    board = (await client.get(path, headers=headers)).json()
    [request_id] = board["awaiting"]
    assert not board["profile"]["sandbox"]
    assert board["admission"] == "awaiting"
    scope = board["history"][0]["scope"]
    sample = collect(
        simulator("normal"), uuid.UUID(target), MODEL, VERSION, datetime.now(BILLING_TZ), scope
    )
    data = sample.model_dump(mode="json")
    data["samples"][0]["cost_micros"] = 720
    run = body | {"revision": request_id, "evidence": data, "request_id": request_id}
    bad = data | {"secret": "do-not-store"}
    assert (
        await client.post(path + "/runs", headers=headers, json=run | {"evidence": bad})
    ).status_code == 422
    recorded = await client.post(path + "/runs", headers=headers, json=run)
    assert recorded.status_code == 201, recorded.text
    board = (await client.get(path, headers=headers)).json()
    assert board["history"][0]["measurement"]["cost_micros"] == 720 and not board["awaiting"]
    replay = body | {"revision": recorded.json(), "evidence": data}
    assert (await client.post(path + "/runs", headers=headers, json=replay)).status_code == 409

    assert board["admission"] == ("eligible" if scope == "full" else "awaiting")
    failed = await client.post(
        path + "/runs",
        headers=headers,
        json=replay | {"evidence": _sample(target, "degraded").model_dump(mode="json")},
    )
    assert failed.status_code == 201
    board = (await client.get(path, headers=headers)).json()
    assert board["admission"] == "hold"
    assert (
        await client.post(
            path + "/profiles",
            headers=headers,
            json=body | {"revision": failed.json(), "evidence": evidence},
        )
    ).status_code == 409

    assert (
        await client.patch(
            f"/api/v1/channels/{direct}",
            headers=headers,
            json={"upstream_model": "new-official-version", "note": "仅官方基准升级"},
        )
    ).status_code == 200
    expired = (await client.get(path, headers=headers)).json()
    assert expired["profile"] is None and expired["admission"] == "expired"
    assert expired["history"][-1]["source_id"] == direct
    assert await schedule(sessionmaker, datetime.now(BILLING_TZ)) == 1


async def test_schedule_once_per_profile_after_same_day_rebuild(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    target = await _create(client, headers, "rebuild")
    path = f"{ROOT}/{target}"
    at = datetime.now(BILLING_TZ)
    revision = 0
    for version in (VERSION, "model-v2"):
        if revision:
            changed = await client.patch(
                f"/api/v1/channels/{target}",
                headers=headers,
                json={"upstream_model": version, "note": "同日换版"},
            )
            assert changed.status_code == 200
            assert (await client.get(path, headers=headers)).json()["profile"] is None
        profile = await client.post(
            path + "/profiles", headers=headers, json={"revision": revision, "note": "重新建档"}
        )
        assert profile.status_code < 300, profile.text
        for _ in range(2):
            assert await schedule(sessionmaker, at) == 0
        board = (await client.get(path, headers=headers)).json()
        checks = [e for e in board["history"] if e.get("profile_id") == profile.json()]
        assert len(checks) == 1
        assert checks[0]["due"] == at.date().isoformat()
        assert checks[0]["version"] == version
        revision = board["revision"]
