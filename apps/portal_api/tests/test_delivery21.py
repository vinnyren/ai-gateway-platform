"""真实回环 SMTP/HTTPS 投递。只向临时接收端发送合成样本，网关使用独立 Valkey 队列。"""

import asyncio
import json
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest
from delivery_inbox import HOST, Inbox, inbox
from portal_fakes import FakeIdP
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_notifications_api import _activate, _signup

from gateway_ext import downstream
from gw_contracts import digest, valkey
from portal_api import billing_delivery, duty_mail, maintenance, notifications, sms
from portal_api.api import digest_routes
from portal_api.settings import Settings

Sessions = async_sessionmaker[AsyncSession]
DUTY = "/api/v1/operations/duty"
DIRECTORY = {"主班": "primary@inbox.invalid", "备班": "backup@inbox.invalid"}


def settings(receiver: Inbox, database_url: str) -> Settings:
    spec = {
        "supplier": "yunpian",
        "config_id": "inbox",
        "base_url": receiver.url + "/v2",
        "access_key_id": "local-only",
        "templates": {"usage_risk": "risk-1"},
    }
    return Settings(
        env="test",
        database_url=database_url,
        smtp_host=HOST,
        smtp_port=receiver.smtp_port,
        smtp_security="none",
        smtp_username="",
        smtp_from="portal@inbox.invalid",
        console_url="https://portal.invalid",
        sms_suppliers=SecretStr(json.dumps([spec])),
        sms_minute_limit=5,
        duty_mailboxes=DIRECTORY,
        email_max_attempts=3,
    )


async def test_duty_recipient_controls_and_retries(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    admin = idp.headers("admin", ["platform_admin"])
    observer = idp.headers("observer", ["auditor"])
    now = datetime.now(UTC)
    shift = {
        "primary_name": "主班",
        "backup_name": "备班",
        "send_mail": True,
        "media": ["邮件", "电话"],
        "starts_at": (now - timedelta(hours=1)).isoformat(),
        "ends_at": (now + timedelta(hours=1)).isoformat(),
        "note": "投递核对",
    }
    body = {"note": "仅演练"}

    async def get_mail() -> dict[str, Any]:
        response = await client.get(DUTY, headers=observer)
        assert response.status_code == 200 and "@inbox.invalid" not in response.text
        assert not response.json()["mail_names"]
        return {r["recipient"]: r for r in response.json()["receipts"] if r["medium"] == "邮件"}

    async with inbox(tmp_path, monkeypatch) as received:
        config = settings(received, database_url)
        transport: Any = client._transport
        monkeypatch.setattr(transport.app.state.settings, "duty_mailboxes", DIRECTORY)
        invalid = shift | {"primary_name": "spoof@inbox.invalid"}
        assert (await client.post(DUTY + "/shifts", headers=admin, json=invalid)).status_code == 422
        assert (await client.post(DUTY + "/shifts", headers=admin, json=shift)).status_code == 200
        assert (await client.post(DUTY + "/drill", headers=admin, json=body)).status_code == 200
        received.refusals = {DIRECTORY["主班"]: 451, DIRECTORY["备班"]: 550}
        assert await maintenance.send_email_task(config) == 1
        initial = await get_mail()
        assert initial["主班"]["next_attempt_at"] and initial["主班"]["mail_error"] == "SMTP 451"
        assert initial["备班"]["mail_status"] == "failed" and not received.mail
        retry = f"{DUTY}/receipts/{initial['备班']['id']}/retry"
        assert (await client.post(retry, headers=observer, json=body)).status_code == 403
        assert (await client.post(retry, headers=admin, json=body)).status_code == 200
        assert (await client.post(retry, headers=admin, json=body)).status_code == 409
        assert await maintenance.send_email_task(config) == 0
        assert [m["To"] for m in received.mail] == [DIRECTORY["备班"]]
        assert (await client.post(retry, headers=admin, json=body)).status_code == 409
        mailer = notifications.SmtpMailer.create(config)
        await asyncio.gather(
            *[
                duty_mail.deliver(sessionmaker, mailer, config, now=now + timedelta(minutes=4))
                for _ in range(2)
            ]
        )
        assert [m["To"] for m in received.mail] == [DIRECTORY["备班"], DIRECTORY["主班"]]
        assert all(
            "P1" in m["Subject"] and "主备接收测试" in m.get_content() for m in received.mail
        )
        final = await get_mail()
        assert all(
            row["mail_status"] == "sent"
            and row["attempts"] == 2
            and row["sent_at"]
            and row["confirmed_at"] is None
            for row in final.values()
        )


async def test_subscribed_billing_and_risk_delivery(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cache_url = os.getenv("WORKER_TEST_VALKEY_URL")
    if not cache_url:
        pytest.skip("需要独立 WORKER_TEST_VALKEY_URL")
    org = await _signup(client, idp, "owner", email="owner@inbox.invalid", email_verified=True)
    await _activate(sessionmaker, org)
    owner = idp.customer_headers("owner")
    async with sessionmaker.begin() as db:
        await db.execute(
            text("""
        UPDATE customer_org SET contact_phone='13800000000',contact_phone_verified_at=now()
        WHERE id=:id
        """),
            {"id": org},
        )
    base = f"/api/v1/customer-orgs/{org}"
    billing = base + "/billing-digest"
    risk = base + "/risk-alerts"
    pref = {"frequency": "monthly", "by_email": True, "by_webhook": True, "thresholds": []}
    assert (await client.put(billing, headers=owner, json=pref)).status_code == 200
    channels = {"wallet_micros": 1000000, "external_media": ["邮件", "短信", "Webhook"]}
    assert (await client.put(risk, headers=owner, json=channels)).status_code == 200
    assert (await client.post(risk + "/drill", headers=owner)).status_code == 200
    assert (await client.post(risk + "/scan", headers=owner)).json() == 1
    assert (await client.post(risk + "/scan", headers=owner)).json() == 0
    now = datetime.now(UTC)
    async with sessionmaker.begin() as db:
        await db.execute(text("UPDATE billing_digest SET changed_at=now()-interval '40 days'"))
    for _ in range(2):
        await digest_routes.deliver(sessionmaker, now)

    async with inbox(tmp_path, monkeypatch) as received, valkey.connect(cache_url) as cache:
        # 队列与回执前缀独立，不消费同一测试库里的其他任务。
        prefix = "test:" + uuid4().hex + ":"
        for name in ("PENDING", "RISK_PENDING", "RECEIPT"):
            monkeypatch.setattr(digest, name, prefix + getattr(digest, name))
        monkeypatch.setattr(downstream, "_shared_client", lambda: cache)
        config = settings(received, database_url)
        received.refusals = {"owner@inbox.invalid": 451}
        assert await maintenance.send_email_task(config) == 0
        assert len(received.mail) == 1
        mailer = notifications.SmtpMailer.create(config)
        future = now + timedelta(minutes=4)
        assert (await notifications.deliver(sessionmaker, mailer, config, now=future)).sent == 1
        assert len(received.mail) == 2
        assert all(m["To"] == "owner@inbox.invalid" for m in received.mail)
        assert any(
            "钱包基准额度" in m["Subject"]
            and "https://portal.invalid/admin/my/notifications" in m.get_content()
            for m in received.mail
        )
        assert any(
            "用量账单订阅" in m["Subject"]
            and "至" in m.get_content()
            and "https://portal.invalid/admin/my/billing" in m.get_content()
            for m in received.mail
        )
        assert await maintenance.send_sms_task(config) == 0
        service = sms.Sms.create(config, sessionmaker)
        try:
            assert (await sms.deliver(sessionmaker, service, now=future)).sent == 1
        finally:
            await service.aclose()
        assert len(received.texts) == 2 and received.texts[0] == received.texts[1]
        form = received.texts[-1]
        assert form["tpl_id"] == ["risk-1"] and form["mobile"] == ["13800000000"]
        assert parse_qs(form["tpl_value"][0])["#level#"] == ["P1"]
        async with httpx.AsyncClient() as probe:
            assert (
                await probe.post(received.url + "/events", json={"test": "unsigned"})
            ).status_code == 401
        for _ in range(2):
            await billing_delivery.publish(sessionmaker, cache_url, now)
        for is_risk in (False, True):
            assert await downstream.dispatch_digest(risk=is_risk)
            assert not await downstream.dispatch_digest(risk=is_risk)
        await billing_delivery.publish(sessionmaker, cache_url, now)
        assert sorted(Counter(received.callbacks).values()) == [2, 2]
        payloads = {json.loads(body)["event"]: json.loads(body) for _, body in received.callbacks}
        assert payloads["billing_digest"]["org"] == org
        event = payloads["usage_risk"]
        assert set(event) == {"id", "org", "level", "event", "observed_at", "expires", "recovered"}
        assert event["org"] == org and event["level"] == "P1" and not event["recovered"]
        [bill] = (await client.get(billing, headers=owner)).json()["deliveries"]
        notices = (await client.get(risk, headers=owner)).json()["receipts"]
        alert = next(row for row in notices if row["id"] == event["id"])
        summary = next(row for row in notices if row["id"] == payloads["billing_digest"]["id"])
        assert summary["webhook"] == "delivered" and summary["http_status"] == 204
        for row in (alert, bill):
            assert row["email"] == "sent" and row["webhook"] == "delivered"
            assert row["http_status"] == 204 and row["webhook_attempts"] == 2
        assert alert["sms"] == "sent" and alert["sms_attempts"] == 2
        assert sorted([alert["email_attempts"], bill["email_attempts"]]) == [1, 2]
        drill = next(row for row in notices if row["title"] == "消息接收演练")
        assert not any(drill[name] for name in ("email", "sms", "webhook"))
        assert (await client.get(risk, headers=idp.customer_headers("outsider"))).status_code == 403
        await cache.delete(*(digest.RECEIPT + event["id"] for event in payloads.values()))


async def test_incident_escalation_recovery_and_hidden_source(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from test_run_center import seed

    now = datetime.now(UTC)
    shift = {
        "primary_name": "主班",
        "backup_name": "备班",
        "media": ["邮件"],
        "send_mail": True,
        "starts_at": (now - timedelta(hours=1)).isoformat(),
        "ends_at": (now + timedelta(hours=1)).isoformat(),
        "note": "核对升级与恢复",
    }
    admin = idp.headers("admin", ["platform_admin"])
    transport: Any = client._transport
    monkeypatch.setattr(transport.app.state.settings, "duty_mailboxes", DIRECTORY)
    assert (await client.post(DUTY + "/shifts", headers=admin, json=shift)).status_code == 200
    for _ in range(6):
        await seed(sessionmaker)
    await seed(sessionmaker, code=0)
    await seed(sessionmaker, task="budget-guard")
    async with inbox(tmp_path, monkeypatch) as received:
        config = settings(received, database_url)
        config.internal_control_enabled = False
        for _ in range(2):
            assert await maintenance.send_email_task(config) == 0
        assert len(received.mail) == 4
        assert Counter(m["To"] for m in received.mail) == {
            DIRECTORY["主班"]: 3,
            DIRECTORY["备班"]: 1,
        }
        assert sorted(m["Subject"].rsplit(" ", 3)[1] for m in received.mail) == [
            "P1",
            "P1",
            "P2",
            "P3",
        ]
        assert sum("任务已恢复" in m.get_content() for m in received.mail) == 1
        assert all("budget-guard" not in m.get_content() for m in received.mail)


async def test_local_preference_never_enables_external_delivery(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: Sessions
) -> None:
    org = await _signup(client, idp, "local", email="local@inbox.invalid", email_verified=True)
    await _activate(sessionmaker, org)
    path = f"/api/v1/customer-orgs/{org}/risk-alerts"
    user = idp.customer_headers("local")
    media = ["短信", "邮件", "Webhook"]
    prefs = {"wallet_micros": 1000000, "media": media}
    assert (
        await client.put(path, headers=user, json=prefs | {"external_media": []})
    ).status_code == 200
    old_client = await client.put(path, headers=user, json=prefs | {"revision": 1})
    assert old_client.json()["external_media"] == []
    assert (await client.post(path + "/scan", headers=user)).json() == 1
    [alert] = (await client.get(path, headers=user)).json()["receipts"]
    assert set(alert["local_media"]) == set(media)
    assert not any(alert[name] for name in ("email", "sms", "webhook"))


async def test_team_thresholds_deliver_primary_and_only_escalate_critical_to_backup(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: Sessions,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from test_api import _setup_dept

    from portal_api import team_alerts

    url = os.getenv("WORKER_TEST_VALKEY_URL")
    if not url:
        pytest.skip("需要隔离 Valkey")
    team, _, _ = await _setup_dept(client, idp)
    now = datetime.now(UTC)
    stream = "budget-test-" + uuid4().hex
    monkeypatch.setattr(team_alerts, "TEAM_SIGNALS", stream)
    transport: Any = client._transport
    monkeypatch.setattr(transport.app.state.settings, "duty_mailboxes", DIRECTORY)
    shift = {
        "primary_name": "主班",
        "backup_name": "备班",
        "send_mail": True,
        "media": ["邮件"],
        "starts_at": (now - timedelta(hours=1)).isoformat(),
        "ends_at": (now + timedelta(hours=1)).isoformat(),
        "note": "分级投递",
    }
    admin = idp.headers("admin", ["platform_admin"])
    assert (await client.post(DUTY + "/shifts", headers=admin, json=shift)).status_code == 200
    async with (
        inbox(tmp_path, monkeypatch) as receiver,
        valkey.connect(url, decode_responses=True) as cache,
    ):
        try:
            for threshold in (70, 85, 95):
                await cache.xadd(
                    stream,
                    {
                        "team": team,
                        "kind": "threshold",
                        "percent": threshold,
                        "spent": threshold * 1_000_000,
                        "limit": 100_000_000,
                        "model": "private-alias",
                    },
                )
            config = settings(receiver, database_url)
            for _ in range(2):
                await team_alerts.deliver(sessionmaker, url)
                assert await maintenance.send_email_task(config) == 0
            assert len(receiver.mail) == 4
            for message in receiver.mail:
                content = message.get_content()
                assert "team_budget" in content and "审计 #" in content
                assert (
                    team not in content
                    and "private-alias" not in content
                    and "000000" not in content
                )
            expected = [
                (DIRECTORY["主班"], "70%"),
                (DIRECTORY["主班"], "85%"),
                (DIRECTORY["主班"], "95%"),
                (DIRECTORY["备班"], "95%"),
            ]
            for address, tag in expected:
                assert (
                    sum(m["To"] == address and tag in m.get_content() for m in receiver.mail) == 1
                )
        finally:
            await cache.delete(stream)
