"""短信（白牌交付）：联系手机验证码、通知发件箱投递与重试、发送记录、黑名单、限额计数。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_sms.providers.memory import MemorySms
from portal_api import sms
from portal_api.models import CustomerOrg, SmsMessage
from portal_api.settings import Settings


async def _signup(client: httpx.AsyncClient, idp: FakeIdP, sub: str) -> str:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub),
    )
    assert r.status_code == 201, r.text
    org_id: str = r.json()["id"]
    return org_id


def _service(client: httpx.AsyncClient) -> sms.Sms:
    transport: Any = client._transport  # httpx.ASGITransport
    service: sms.Sms = transport.app.state.sms
    return service


def _memory(service: sms.Sms) -> MemorySms:
    assert service.gateway is not None
    blend = service.gateway.blends()[0]
    assert isinstance(blend, MemorySms)
    return blend


async def test_contact_phone_verification(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _signup(client, idp, "amy")
    me = idp.customer_headers("amy")
    url = f"/api/v1/customer-orgs/{org_id}/contact-phone"

    r = await client.post(f"{url}/code", json={"phone": "12345"}, headers=me)
    assert r.status_code == 422
    r = await client.post(
        f"{url}/code", json={"phone": "13800001111"}, headers=idp.headers("ops-1", ["operations"])
    )
    assert r.status_code == 403  # 只有本组织管理员能改联系手机

    r = await client.post(f"{url}/code", json={"phone": "138-0000-1111"}, headers=me)
    assert r.status_code == 202, r.text
    assert r.json() == {"expires_in_s": 300}
    sent = _memory(_service(client)).sent[-1]
    assert sent.phones == ("13800001111",) and sent.template_id == "verify_code"
    code = sent.params["code"]
    assert list(sent.params) == ["code", "minutes"] and len(code) == 6

    # 每分钟 1 条：立即再要验证码被拦，拦截也留发送记录
    r = await client.post(f"{url}/code", json={"phone": "13800001111"}, headers=me)
    assert r.status_code == 429

    wrong = "000000" if code != "000000" else "111111"
    r = await client.put(url, json={"phone": "13800001111", "code": wrong}, headers=me)
    assert r.status_code == 422
    r = await client.put(url, json={"phone": "13900001111", "code": code}, headers=me)
    assert r.status_code == 422  # 号码不符
    r = await client.put(url, json={"phone": "13800001111", "code": code}, headers=me)
    assert r.status_code == 200, r.text
    assert r.json()["contact_phone_masked"] == "138****1111"
    assert r.json()["contact_phone_verified_at"]
    r = await client.put(url, json={"phone": "13800001111", "code": code}, headers=me)
    assert r.status_code == 422  # 验证码只能用一次

    r = await client.get(f"/api/v1/customer-orgs/{org_id}/sms-messages", headers=me)
    assert [(m["template"], m["status"]) for m in r.json()] == [
        ("verify_code", "skipped"),
        ("verify_code", "sent"),
    ]
    assert all(m["phone_masked"] == "138****1111" for m in r.json())
    async with sessionmaker() as session:
        rows = (await session.scalars(select(SmsMessage))).all()
        # 发送记录不存验证码与明文号码
        assert all(m.phone is None and m.params.get("code") in (None, "******") for m in rows)


async def test_code_attempts_exhausted(client: httpx.AsyncClient, idp: FakeIdP) -> None:
    org_id = await _signup(client, idp, "bea")
    me = idp.customer_headers("bea")
    url = f"/api/v1/customer-orgs/{org_id}/contact-phone"
    assert (await client.post(f"{url}/code", json={"phone": "13700002222"}, headers=me)).is_success
    code = _memory(_service(client)).sent[-1].params["code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        r = await client.put(url, json={"phone": "13700002222", "code": wrong}, headers=me)
        assert r.status_code == 422
    r = await client.put(url, json={"phone": "13700002222", "code": code}, headers=me)
    assert r.status_code == 422 and "expired" in r.text


async def _verified_org(
    client: httpx.AsyncClient, idp: FakeIdP, sm: async_sessionmaker[AsyncSession], sub: str
) -> str:
    org_id = await _signup(client, idp, sub)
    async with sm() as session, session.begin():
        await session.execute(
            text(
                "UPDATE customer_org SET status = 'active', contact_phone = '13600003333',"
                " contact_phone_verified_at = now() WHERE id = :id"
            ),
            {"id": uuid.UUID(org_id)},
        )
    return org_id


async def test_freeze_notifies_and_delivers(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _verified_org(client, idp, sessionmaker, "cat")
    ops = idp.headers("ops-1", ["operations"])
    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/freeze", json={"note": "监管要求"}, headers=ops
    )
    assert r.status_code == 200, r.text
    r = await client.get("/api/v1/sms-messages", params={"status": "pending"}, headers=ops)
    assert [(m["template"], m["phone_masked"]) for m in r.json()] == [("frozen", "136****3333")]

    service = _service(client)
    run = await sms.deliver(sessionmaker, service)
    assert (run.sent, run.failed, run.retrying) == (1, [], 0)
    assert _memory(service).sent[-1].params == {"org": "cat 科技"}
    async with sessionmaker() as session:
        message = (await session.scalars(select(SmsMessage))).one()
        assert (message.status, message.phone, message.config_id) == ("sent", None, "memory")
    assert (await sms.deliver(sessionmaker, service)).sent == 0  # 不重复投递

    r = await client.get("/api/v1/sms-messages", headers=idp.customer_headers("cat"))
    assert r.status_code == 403


async def test_blacklist_and_unverified(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    ops = idp.headers("ops-1", ["operations"])
    org_id = await _verified_org(client, idp, sessionmaker, "dan")
    r = await client.post(
        "/api/v1/sms-blacklist", json={"phones": ["13600003333"], "note": "投诉"}, headers=ops
    )
    assert r.status_code == 204, r.text
    async with sessionmaker() as session, session.begin():
        org = await session.get(CustomerOrg, uuid.UUID(org_id))
        assert org is not None
        assert await sms.notify(session, org, "overdue_suspended", {}) is not None
        verified_at, org.contact_phone_verified_at = org.contact_phone_verified_at, None
        assert await sms.notify(session, org, "overdue_suspended", {}) is None  # 未验证不发
        org.contact_phone_verified_at = verified_at
    run = await sms.deliver(sessionmaker, _service(client))
    assert (run.sent, run.skipped) == (0, 1)
    r = await client.get("/api/v1/sms-messages", params={"status": "skipped"}, headers=ops)
    assert "黑名单" in r.json()[0]["error"]

    r = await client.post(
        "/api/v1/sms-blacklist/remove",
        json={"phones": ["13600003333"], "note": "撤销"},
        headers=ops,
    )
    assert r.status_code == 204
    assert not await _service(client).blacklist._dao.is_member(
        "sms:blacklist:global", "13600003333"
    )


async def test_retry_then_fail(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _verified_org(client, idp, sessionmaker, "eve")
    settings = Settings(
        sms_suppliers=SecretStr('[{"supplier": "memory", "config_id": "down", "fail": true}]'),
        sms_max_attempts=2,
        sms_minute_limit=100,
    )
    service = sms.Sms.create(settings, sessionmaker)
    async with sessionmaker() as session, session.begin():
        org = await session.get(CustomerOrg, uuid.UUID(org_id))
        assert org is not None
        await sms.notify(
            session,
            org,
            "statement_issued",
            {"period": "2026-11", "amount": sms.yuan(123_456_789), "due_date": "2026-12-11"},
        )
    now = datetime.now(UTC)
    first = await sms.deliver(sessionmaker, service, now=now)
    assert (first.retrying, first.failed) == (1, [])
    assert (await sms.deliver(sessionmaker, service, now=now)).retrying == 0  # 未到重试时间
    second = await sms.deliver(sessionmaker, service, now=now + timedelta(minutes=3))
    assert len(second.failed) == 1
    async with sessionmaker() as session:
        message = (await session.scalars(select(SmsMessage))).one()
        assert (message.status, message.attempts, message.phone) == ("failed", 2, None)
        assert message.error == "down: FAIL"  # 只记厂商与业务码，不存厂商原始应答
        assert message.params == {
            "org": "eve 科技",
            "period": "2026-11",
            "amount": "123.46",
            "due_date": "2026-12-11",
        }


async def test_delivery_order_contact_and_rate_limit(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _verified_org(client, idp, sessionmaker, "fay")
    service = _service(client)
    async with sessionmaker() as session, session.begin():
        org = await session.get(CustomerOrg, uuid.UUID(org_id))
        assert org is not None
        values = {"period": "2026-11", "amount": "1.00", "due_date": "2026-12-11"}
        await sms.notify(session, org, "statement_issued", values)
        await sms.notify(session, org, "overdue_suspended", {})
        # 排队期间换了联系手机：投递按新号码发
        org.contact_phone = "13600004444"
    now = datetime.now(UTC)
    first = await sms.deliver(sessionmaker, service, now=now)
    # 第一条发出；第二条撞上每分钟 1 条的限额：改期一分钟，不算一次尝试
    assert (first.sent, first.retrying, first.skipped) == (1, 1, 0)
    sent = _memory(service).sent[-1]
    assert sent.phones == ("13600004444",)
    # JSONB 不保留键序，腾讯云、华为云按位置取值：投递时按模板顺序重排
    assert list(sent.params) == ["org", "period", "amount", "due_date"]
    async with sessionmaker() as session:
        waiting = await session.scalar(select(SmsMessage).where(SmsMessage.status == "pending"))
        assert waiting is not None
        assert (waiting.attempts, waiting.phone_masked) == (0, "136****4444")
        assert waiting.next_attempt_at >= now + timedelta(seconds=60)
        assert waiting.error is not None and "频繁" in waiting.error


async def test_pg_counter(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    dao = sms.PgDao(sessionmaker)
    assert [await dao.incr("k", 60) for _ in range(3)] == [1, 2, 3]
    await dao.decr("k")
    assert await dao.incr("k", 60) == 3
    async with sessionmaker() as session, session.begin():
        await session.execute(text("UPDATE sms_counter SET expires_at = now() - interval '1 s'"))
    assert await dao.incr("k", 60) == 1  # 过期后重新计
    async with sessionmaker() as session, session.begin():
        await session.execute(text("UPDATE sms_counter SET expires_at = now() - interval '1 s'"))
    assert await sms.prune_counters(sessionmaker) == 1


def test_prod_requires_configured_suppliers() -> None:
    assert sms.supplier_specs(Settings(env="prod")) == []
    with pytest.raises(ValueError, match="memory"):
        memory = SecretStr('[{"supplier": "memory"}]')
        sms.supplier_specs(Settings(env="prod", sms_suppliers=memory))
