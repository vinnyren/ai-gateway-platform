"""客户通知：站内信、通知邮件发件箱与投递、登录同步已验证邮箱。"""

import smtplib
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import httpx
import pytest
from portal_fakes import FakeIdP
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import notifications, sms
from portal_api.models import CustomerOrg, EmailMessage, Member
from portal_api.settings import Settings

SETTINGS = Settings(
    smtp_host="smtp.example.com",
    smtp_from="noreply@example.com",
    brand_name="星河智算",
    console_url="https://portal.example.com/",
    email_max_attempts=2,
)


class FakeMailer:
    def __init__(
        self,
        fail: list[notifications.MailError] | None = None,
        refuse: list[dict[str, int]] | None = None,
    ) -> None:
        self.sent: list[tuple[list[str], str, str]] = []
        self.fail = fail or []
        self.refuse = refuse or []  # 每次投递被拒收的收件人与应答码

    async def send(self, to: Sequence[str], subject: str, body: str) -> dict[str, int]:
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append((list(to), subject, body))
        return self.refuse.pop(0) if self.refuse else {}


async def _signup(client: httpx.AsyncClient, idp: FakeIdP, sub: str, **claims: Any) -> str:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub, **claims),
    )
    assert r.status_code == 201, r.text
    org_id: str = r.json()["id"]
    return org_id


async def _activate(sm: async_sessionmaker[AsyncSession], org_id: str) -> None:
    async with sm() as session, session.begin():
        await session.execute(
            text("UPDATE customer_org SET status = 'active' WHERE id = :id"),
            {"id": uuid.UUID(org_id)},
        )


async def _member_email(sm: async_sessionmaker[AsyncSession], sub: str) -> str | None:
    async with sm() as session:
        member = await session.scalar(select(Member).where(Member.idp_subject == sub))
        assert member is not None
        return member.email


async def test_member_email_synced_only_when_verified(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await _signup(client, idp, "eel", email="eel@example.com", email_verified=False)
    assert await _member_email(sessionmaker, "eel") is None

    r = await client.get(
        "/api/v1/me",
        headers=idp.customer_headers("eel", email="eel@example.com", email_verified=True),
    )
    assert r.status_code == 200 and r.json()["member"]["email"] == "eel@example.com"
    assert await _member_email(sessionmaker, "eel") == "eel@example.com"

    # 令牌里没有已验证邮箱时保留原值；换了已验证邮箱则跟着换
    await client.get("/api/v1/me", headers=idp.customer_headers("eel"))
    assert await _member_email(sessionmaker, "eel") == "eel@example.com"
    await client.get(
        "/api/v1/me",
        headers=idp.customer_headers("eel", email="new@example.com", email_verified=True),
    )
    assert await _member_email(sessionmaker, "eel") == "new@example.com"


async def test_freeze_writes_notification_and_email(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    admin = idp.customer_headers("fox", email="fox@example.com", email_verified=True)
    org_id = await _signup(client, idp, "fox", email="fox@example.com", email_verified=True)
    await _activate(sessionmaker, org_id)
    # 普通成员有已验证邮箱也不收通知邮件，但能看到站内信
    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/members",
        json={"idp_subject": "fox-dev", "display_name": "dev", "role": "org_member"},
        headers=admin,
    )
    assert r.status_code == 201, r.text
    dev = idp.customer_headers("fox-dev", email="dev@example.com", email_verified=True)
    assert (await client.get("/api/v1/me", headers=dev)).status_code == 200

    ops = idp.headers("ops-1", ["operations"])
    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/freeze", json={"note": "监管要求"}, headers=ops
    )
    assert r.status_code == 200, r.text

    r = await client.get(f"/api/v1/customer-orgs/{org_id}/notifications", headers=admin)
    body = r.json()
    assert body["unread"] == 1
    [item] = body["items"]
    assert (item["kind"], item["title"], item["unread"]) == ("frozen", "组织已被冻结", True)
    assert item["body"].startswith("fox 科技：")

    r = await client.get("/api/v1/email-messages", params={"status": "pending"}, headers=ops)
    assert [m["kind"] for m in r.json()] == ["frozen"]
    assert (await client.get("/api/v1/email-messages", headers=admin)).status_code == 403

    mailer = FakeMailer()
    run = await notifications.deliver(sessionmaker, mailer, SETTINGS)
    assert (run.sent, run.failed, run.retrying, run.skipped) == (1, [], 0, 0)
    [(to, subject, text_)] = mailer.sent
    assert to == ["fox@example.com"]
    assert subject == "[星河智算] 组织已被冻结"
    assert "https://portal.example.com/console" in text_
    assert (await notifications.deliver(sessionmaker, mailer, SETTINGS)).sent == 0

    r = await client.get(f"/api/v1/customer-orgs/{org_id}/email-messages", headers=admin)
    [message] = r.json()
    assert (message["status"], message["recipients_masked"]) == ("sent", ["f***@example.com"])

    # 已读只影响当前成员；员工不能替成员标已读
    r = await client.post(f"/api/v1/customer-orgs/{org_id}/notifications/read", headers=admin)
    assert r.status_code == 204
    r = await client.get(f"/api/v1/customer-orgs/{org_id}/notifications", headers=admin)
    assert r.json()["unread"] == 0 and not r.json()["items"][0]["unread"]
    r = await client.get(f"/api/v1/customer-orgs/{org_id}/notifications", headers=dev)
    assert r.json()["unread"] == 1
    r = await client.post(f"/api/v1/customer-orgs/{org_id}/notifications/read", headers=ops)
    assert r.status_code == 403
    r = await client.get(f"/api/v1/customer-orgs/{org_id}/notifications", headers=ops)
    assert r.status_code == 200 and r.json()["unread"] == 0

    # 其他组织的成员看不到
    await _signup(client, idp, "gnu")
    r = await client.get(
        f"/api/v1/customer-orgs/{org_id}/notifications", headers=idp.customer_headers("gnu")
    )
    assert r.status_code == 403


async def _queue(sm: async_sessionmaker[AsyncSession], org_id: str) -> None:
    async with sm() as session, session.begin():
        org = await session.get(CustomerOrg, uuid.UUID(org_id))
        assert org is not None
        await notifications.notify(
            session,
            org,
            "statement_issued",
            {"period": "2026-11", "amount": "12.30", "due_date": "2026-12-16"},
        )


async def _statuses(sm: async_sessionmaker[AsyncSession]) -> list[tuple[str, int, str | None]]:
    async with sm() as session:
        rows = await session.scalars(select(EmailMessage).order_by(EmailMessage.created_at))
        return [(m.status, m.attempts, m.error) for m in rows]


async def test_skipped_without_smtp_or_admin_email(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _signup(client, idp, "hog", email="hog@example.com", email_verified=True)
    await _queue(sessionmaker, org_id)
    run = await notifications.deliver(sessionmaker, None, SETTINGS)
    assert run.skipped == 1
    assert await _statuses(sessionmaker) == [("skipped", 1, "邮件未配置")]

    other = await _signup(client, idp, "ibis")  # 管理员没有已验证邮箱
    await _queue(sessionmaker, other)
    run = await notifications.deliver(sessionmaker, FakeMailer(), SETTINGS)
    assert run.skipped == 1
    assert (await _statuses(sessionmaker))[1] == ("skipped", 1, "组织管理员都没有已验证的邮箱")


async def test_retry_then_fail_and_permanent_error(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _signup(client, idp, "jay", email="jay@example.com", email_verified=True)
    await _queue(sessionmaker, org_id)
    mailer = FakeMailer(
        [notifications.MailError("TimeoutError"), notifications.MailError("TimeoutError")]
    )
    run = await notifications.deliver(sessionmaker, mailer, SETTINGS)
    assert run.retrying == 1
    assert await _statuses(sessionmaker) == [("pending", 1, "TimeoutError")]
    # 退避期内不再投递
    assert (await notifications.deliver(sessionmaker, mailer, SETTINGS)).retrying == 0
    later = datetime.now(UTC) + timedelta(hours=1)
    run = await notifications.deliver(sessionmaker, mailer, SETTINGS, now=later)
    assert len(run.failed) == 1
    assert await _statuses(sessionmaker) == [("failed", 2, "TimeoutError")]

    await _queue(sessionmaker, org_id)
    mailer = FakeMailer([notifications.MailError("SMTP 550", permanent=True)])
    run = await notifications.deliver(sessionmaker, mailer, SETTINGS)
    assert len(run.failed) == 1
    assert (await _statuses(sessionmaker))[1] == ("failed", 1, "SMTP 550")


async def test_statement_notification_text(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _signup(client, idp, "kite")
    await _queue(sessionmaker, org_id)
    r = await client.get(
        f"/api/v1/customer-orgs/{org_id}/notifications", headers=idp.customer_headers("kite")
    )
    [item] = r.json()["items"]
    assert item["title"] == "2026-11 月结账单已出"
    assert "应付 ¥12.30，请在 2026-12-16 前付款" in item["body"]


async def _add_admin(
    client: httpx.AsyncClient, idp: FakeIdP, org_id: str, admin: dict[str, str], sub: str
) -> None:
    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/members",
        json={"idp_subject": sub, "display_name": sub, "role": "org_admin"},
        headers=admin,
    )
    assert r.status_code == 201, r.text
    headers = idp.customer_headers(sub, email=f"{sub}@example.com", email_verified=True)
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 200


async def _message(sm: async_sessionmaker[AsyncSession]) -> EmailMessage:
    async with sm() as session:
        message = (await session.scalars(select(EmailMessage))).one()
        return message


async def test_partially_refused_recipients(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    claims = {"email": "lark@example.com", "email_verified": True}
    org_id = await _signup(client, idp, "lark", **claims)
    await _add_admin(client, idp, org_id, idp.customer_headers("lark", **claims), "lark-cfo")
    await _queue(sessionmaker, org_id)

    # 第二位管理员暂时被拒收（灰名单 450）：已送达的那位不再重发，只重试被拒的
    mailer = FakeMailer(refuse=[{"lark-cfo@example.com": 450}])
    run = await notifications.deliver(sessionmaker, mailer, SETTINGS)
    assert run.retrying == 1 and run.failed == []
    message = await _message(sessionmaker)
    assert message.status == "pending" and message.sent_at is not None
    assert message.error == "暂时被拒收，稍后重试：l***@example.com 450"
    later = datetime.now(UTC) + timedelta(hours=1)
    run = await notifications.deliver(sessionmaker, mailer, SETTINGS, now=later)
    assert run.sent == 1
    assert [to for to, _, _ in mailer.sent] == [
        ["lark@example.com", "lark-cfo@example.com"],
        ["lark-cfo@example.com"],
    ]
    message = await _message(sessionmaker)
    assert (message.status, message.error, message.refused_masked) == ("sent", None, [])


async def test_permanently_refused_recipient_fails_without_retry(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    claims = {"email": "mole@example.com", "email_verified": True}
    org_id = await _signup(client, idp, "mole", **claims)
    await _add_admin(client, idp, org_id, idp.customer_headers("mole", **claims), "mole-cfo")
    await _queue(sessionmaker, org_id)

    mailer = FakeMailer(refuse=[{"mole-cfo@example.com": 550}])
    run = await notifications.deliver(sessionmaker, mailer, SETTINGS)
    assert len(run.failed) == 1
    message = await _message(sessionmaker)
    assert message.status == "failed" and message.sent_at is not None  # 另一位已送达
    assert message.refused_masked == ["m***@example.com 550"]
    assert message.error == "收件人被拒收：m***@example.com 550"
    assert len(mailer.sent) == 1


async def test_temporary_refusal_exhausts_retries(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _signup(client, idp, "newt", email="newt@example.com", email_verified=True)
    await _queue(sessionmaker, org_id)
    mailer = FakeMailer(refuse=[{"newt@example.com": 451}, {"newt@example.com": 451}])
    assert (await notifications.deliver(sessionmaker, mailer, SETTINGS)).retrying == 1
    later = datetime.now(UTC) + timedelta(hours=1)
    run = await notifications.deliver(sessionmaker, mailer, SETTINGS, now=later)
    assert len(run.failed) == 1  # email_max_attempts=2
    message = await _message(sessionmaker)
    assert (message.status, message.sent_at) == ("failed", None)
    assert message.error == "收件人被拒收：n***@example.com 451"


def test_render_requires_all_values() -> None:
    with pytest.raises(ValueError, match="period"):
        notifications.render("statement_issued", {"org": "x"})
    # 所有通知都必须指定投递范围，纯站内信不允许有外发模板
    assert {"ledger_adjusted", "statement_notice", "statement_limited"} == notifications.INBOX_ONLY
    assert notifications.INBOX_ONLY.isdisjoint(sms.TEMPLATES)
    assert set(notifications.TEMPLATES) >= notifications.INBOX_ONLY
    assert set(notifications.TEMPLATES) - notifications.INBOX_ONLY <= set(sms.TEMPLATES)


async def test_internal_financial_notice_stays_inbox_only(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def disallow_sms(*args: Any, **kwargs: Any) -> None:
        pytest.fail("站内财务提醒不得发送短信")

    monkeypatch.setattr(sms, "notify", disallow_sms)
    org_id = await _signup(client, idp, "finance-notice")
    async with sessionmaker() as session, session.begin():
        org = await session.get(CustomerOrg, uuid.UUID(org_id))
        assert org is not None
        for kind in notifications.INBOX_ONLY:
            note = await notifications.notify(
                session,
                org,
                kind,
                {
                    "account": "实付",
                    "change": "+1",
                    "entry": "ref",
                    "period": "2026-11",
                    "due_date": "2026-12-20",
                },
            )
            assert note.id and note.kind == kind
            assert (
                await session.scalar(
                    select(EmailMessage).where(EmailMessage.notification_id == note.id)
                )
                is None
            )


class _FakeSmtp:
    instances: ClassVar[list["_FakeSmtp"]] = []
    fail: ClassVar[Exception | None] = None
    refused: ClassVar[dict[str, tuple[int, bytes]]] = {}

    def __init__(self, host: str, port: int, **kwargs: Any) -> None:
        self.calls: list[tuple[str, Any]] = [("connect", (host, port))]
        _FakeSmtp.instances.append(self)

    def __enter__(self) -> "_FakeSmtp":
        return self

    def __exit__(self, *exc: object) -> None:
        self.calls.append(("quit", None))

    def starttls(self, context: Any = None) -> None:
        self.calls.append(("starttls", None))

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", (user, password)))

    def send_message(self, message: Any) -> dict[str, tuple[int, bytes]]:
        if _FakeSmtp.fail is not None:
            raise _FakeSmtp.fail
        self.calls.append(("send", message))
        return _FakeSmtp.refused


@pytest.mark.parametrize(("security", "cls"), [("ssl", "SMTP_SSL"), ("starttls", "SMTP")])
async def test_smtp_mailer(monkeypatch: pytest.MonkeyPatch, security: str, cls: str) -> None:
    _FakeSmtp.instances, _FakeSmtp.fail, _FakeSmtp.refused = [], None, {}
    monkeypatch.setattr(smtplib, cls, _FakeSmtp)
    settings = SETTINGS.model_copy(
        update={
            "smtp_security": security,
            "smtp_username": "user",
            "smtp_password": SecretStr("pw"),
        }
    )
    mailer = notifications.SmtpMailer.create(settings)
    assert mailer is not None
    assert await mailer.send(["a@example.com", "b@example.com"], "[星河智算] 测试", "正文") == {}
    [smtp] = _FakeSmtp.instances
    names = [c[0] for c in smtp.calls]
    expected = ["connect", "starttls", "login", "send", "quit"]
    if security != "starttls":
        expected.remove("starttls")
    assert names == expected
    message = smtp.calls[names.index("send")][1]
    assert message["To"] == "a@example.com, b@example.com"
    assert message["Subject"] == "[星河智算] 测试"
    assert "星河智算" in str(message["From"]) and "noreply@example.com" in str(message["From"])

    # 部分拒收：smtplib 不抛异常、返回被拒的收件人；全部拒收时抛 SMTPRecipientsRefused
    _FakeSmtp.refused = {"b@example.com": (450, b"greylisted")}
    assert await mailer.send(["a@example.com", "b@example.com"], "s", "b") == {"b@example.com": 450}
    _FakeSmtp.refused = {}
    _FakeSmtp.fail = smtplib.SMTPRecipientsRefused(
        {"a@example.com": (451, b"try later"), "b@example.com": (550, b"no such user")}
    )
    assert await mailer.send(["a@example.com", "b@example.com"], "s", "b") == {
        "a@example.com": 451,
        "b@example.com": 550,
    }
    _FakeSmtp.fail = smtplib.SMTPResponseException(535, b"auth failed")
    with pytest.raises(notifications.MailError) as permanent:
        await mailer.send(["a@example.com"], "s", "b")
    assert permanent.value.permanent
    _FakeSmtp.fail = smtplib.SMTPServerDisconnected("gone")
    with pytest.raises(notifications.MailError) as transient:
        await mailer.send(["a@example.com"], "s", "b")
    assert not transient.value.permanent


def test_mailer_config() -> None:
    assert notifications.SmtpMailer.create(Settings()) is None
    with pytest.raises(ValueError, match="FROM"):
        notifications.SmtpMailer.create(Settings(smtp_host="h"))
    with pytest.raises(ValueError, match="SECURITY"):
        notifications.SmtpMailer.create(
            Settings(smtp_host="h", smtp_from="a@b.c", smtp_security="x")
        )
    assert notifications.mask_email("alice@example.com") == "a***@example.com"
