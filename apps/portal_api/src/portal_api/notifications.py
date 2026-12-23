"""客户通知（方案 5.9、5.14）：出账、逾期停用、违规冻结、充值到账、实名审核结果，
以及余额、授信、套餐到期的阈值提醒（portal_api.alerts）。

一次通知在调用方的业务事务里同时写三处，与状态变更同生共死：
- 站内信（customer_notification）：组织全体成员在控制台看到，按成员的已读水位算未读；
- 通知邮件发件箱（email_message）：send-email 任务投递给组织在职管理员的已验证邮箱；
- 短信发件箱（sms_message，见 portal_api.sms）：发到组织已验证的联系手机。

邮件与短信都在投递时才取收件人，排队期间换了邮箱或号码不会发到旧地址；
SMTP 或短信厂商故障只影响投递，不影响出账、停用、冻结本身。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import smtplib
import ssl
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage as MimeMessage
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import sms
from portal_api.models import (
    CustomerNotification,
    CustomerOrg,
    EmailMessage,
    EmailStatus,
    Member,
    MemberRole,
    MemberStatus,
)
from portal_api.settings import Settings

logger = logging.getLogger("portal_api.notifications")

# 调账流水及授信阶段仅在已认证的门户内展示，即使调用方使用默认值也不外发。
INBOX_ONLY = frozenset({"ledger_adjusted", "statement_notice", "statement_limited"})

# 通知类别 → (标题, 正文)。多渠道变量与短信模板同名，org 由 notify 填入
TEMPLATES: dict[str, tuple[str, str]] = {
    "ledger_adjusted": (
        "余额调账已复核",
        "{org} 的{account}账户变动 {change} 元。请在账单中核对流水 {entry}。",
    ),
    "statement_issued": (
        "{period} 月结账单已出",
        "{org}：{period} 月结账单已出，应付 ¥{amount}，请在 {due_date} 前付款。"
        "可在控制台「充值与账单」查看账单明细并付款。",
    ),
    "statement_notice": (
        "{period} 账单即将到期",
        "{org} 的 {period} 账单请在 {due_date} 前结清，逾期将限制签发新令牌和提高授信。",
    ),
    "statement_limited": (
        "{period} 账单超过付款期限",
        "{org} 的 {period} 账单已过 {due_date}。暂不能签发新令牌或提额，"
        "宽限期后暂停授信。请联系财务核销。",
    ),
    "overdue_suspended": (
        "授信额度已暂停",
        "{org}：月结账单逾期未结清，授信额度已暂停，当前仅可使用余额。结清逾期账单后自动恢复。",
    ),
    "frozen": (
        "组织已被冻结",
        "{org}：组织因内容安全违规被冻结，全部调用已暂停。如有异议请联系平台运营复核。",
    ),
    "top_up_credited": (
        "充值 ¥{amount} 已到账",
        "{org}：充值 ¥{amount} 已到账，可在控制台「充值与账单」查看余额与流水。",
    ),
    "usage_risk": ("{level} · {subject}", "{org}：{detail}"),
    "balance_low": (
        "余额不足 ¥{threshold}",
        "{org}：可用余额 ¥{balance}，已低于提醒阈值 ¥{threshold}。余额用尽后调用将被拒绝，"
        "请及时充值。提醒阈值可在控制台「通知」里调整。",
    ),
    "credit_near_limit": (
        "授信额度即将用尽",
        "{org}：授信额度已用 ¥{used}，额度 ¥{limit}。用尽后调用将被拒绝，"
        "可充值或联系平台运营调整额度。",
    ),
    "plan_expiring": (
        "套餐「{plan}」即将到期",
        "{org}：套餐「{plan}」有效期至 {expires_on}，到期后未用完的额度作废。"
        "如需继续使用请在控制台续购。",
    ),
    "kyc_verified": (
        "实名认证已通过",
        "{org}：实名认证已通过。",
    ),
    "kyc_rejected": (
        "实名认证未通过",
        "{org}：实名认证未通过，原因：{reason}。可在控制台修改资料后重新提交。",
    ),
}


# customer_notification.title 的列宽；变量（如 200 字的套餐名）可能把标题撑超，截断而不是插入失败
TITLE_MAX = 200


def render(kind: str, values: dict[str, str]) -> tuple[str, str]:
    title, body = TEMPLATES[kind]
    try:
        title, body = title.format(**values), body.format(**values)
    except KeyError as exc:
        raise ValueError(f"通知 {kind} 缺少变量：{exc.args[0]}") from exc
    if len(title) > TITLE_MAX:
        title = title[: TITLE_MAX - 1] + "…"
    return title, body


async def notify(
    session: AsyncSession,
    org: CustomerOrg,
    kind: str,
    values: dict[str, str],
    *,
    by_email: bool = True,
    by_sms: bool = True,
) -> CustomerNotification:
    """在调用方的事务里写站内信、通知邮件与短信发件箱。"""
    title, body = render(kind, {"org": org.name, **values})
    notification = CustomerNotification(customer_org_id=org.id, kind=kind, title=title, body=body)
    session.add(notification)
    await session.flush()
    if kind in INBOX_ONLY:
        return notification
    if by_email:
        session.add(
            EmailMessage(
                customer_org_id=org.id,
                notification_id=notification.id,
                kind=kind,
                recipients_masked=[],
                status=EmailStatus.PENDING.value,
                attempts=0,
            )
        )
    message = await sms.notify(session, org, kind, values) if by_sms else None
    if message is not None:
        message.notification_id = notification.id
    await session.flush()
    return notification


# ---- 站内信 ----


async def unread_count(session: AsyncSession, member: Member) -> int:
    query = select(func.count()).where(
        CustomerNotification.customer_org_id == member.customer_org_id
    )
    if member.notifications_read_at is not None:
        query = query.where(CustomerNotification.created_at > member.notifications_read_at)
    return int(await session.scalar(query) or 0)


async def mark_read(session: AsyncSession, member: Member) -> None:
    """把已读水位推到组织最新一条通知（而不是当前时间，避免时钟偏差吞掉刚写入的通知）。"""
    latest = await session.scalar(
        select(func.max(CustomerNotification.created_at)).where(
            CustomerNotification.customer_org_id == member.customer_org_id
        )
    )
    if latest is not None and (
        member.notifications_read_at is None or latest > member.notifications_read_at
    ):
        member.notifications_read_at = latest


def sync_member_email(member: Member, email: str | None) -> bool:
    """登录时把 IdP 已验证的邮箱同步到成员；令牌里没有已验证邮箱时保留原值。"""
    if email and member.email != email:
        member.email = email
        return True
    return False


# ---- 邮件投递 ----


class MailError(Exception):
    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


# 被拒收的收件人 → SMTP 应答码。4xx 是暂时拒收（灰名单、限流），下次重试；5xx 是永久拒收
Refused = dict[str, int]


class Mailer(Protocol):
    async def send(self, to: Sequence[str], subject: str, body: str) -> Refused:
        """发一封邮件；返回被拒收的收件人（全部接受时为空）。整封发不出去时抛 MailError。"""
        ...


@dataclass
class SmtpMailer:
    """标准库 smtplib，放到线程里跑；不引入第三方 SMTP 依赖。"""

    settings: Settings

    @classmethod
    def create(cls, settings: Settings) -> SmtpMailer | None:
        if not settings.smtp_host:
            return None
        if not settings.smtp_from:
            raise ValueError("PORTAL_SMTP_FROM 必填")
        if settings.smtp_security not in ("ssl", "starttls", "none"):
            raise ValueError("PORTAL_SMTP_SECURITY 只能是 ssl、starttls 或 none")
        return cls(settings)

    def message(self, to: Sequence[str], subject: str, body: str) -> MimeMessage:
        s = self.settings
        message = MimeMessage()
        message["From"] = Address(display_name=s.brand_name, addr_spec=s.smtp_from)
        message["To"] = ", ".join(to)
        message["Subject"] = " ".join(subject.splitlines())
        message.set_content(body)
        return message

    async def send(self, to: Sequence[str], subject: str, body: str) -> Refused:
        return await asyncio.to_thread(self._send, self.message(to, subject, body))

    def _send(self, message: MimeMessage) -> Refused:
        s = self.settings
        context = ssl.create_default_context()
        try:
            smtp: smtplib.SMTP
            if s.smtp_security == "ssl":
                smtp = smtplib.SMTP_SSL(
                    s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_s, context=context
                )
            else:
                smtp = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_s)
            with smtp:
                if s.smtp_security == "starttls":
                    smtp.starttls(context=context)
                if s.smtp_username:
                    smtp.login(s.smtp_username, s.smtp_password.get_secret_value())
                # 部分收件人被拒收时不抛异常，而是返回被拒收的那些
                refused = smtp.send_message(message)
        except smtplib.SMTPRecipientsRefused as exc:
            # 全部被拒收：按各自的应答码区分暂时与永久
            refused = exc.recipients
        except smtplib.SMTPResponseException as exc:
            # 5xx 是永久错误（认证失败、发件人被拒），重试无用
            raise MailError(f"SMTP {exc.smtp_code}", permanent=500 <= exc.smtp_code < 600) from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError(type(exc).__name__) from exc
        return {addr: int(code) for addr, (code, _) in refused.items()}


def _digest(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


def compose(settings: Settings, notification: CustomerNotification) -> tuple[str, str]:
    subject = f"[{settings.brand_name}] {notification.title}"
    lines = [notification.body, ""]
    if settings.console_url:
        # 只使用固定的站内路径，接收人仍须登录并通过页面与接口授权。
        target = {
            "billing_digest": "/admin/my/billing",
            "budget_threshold": "/admin/my/billing",
            "usage_risk": "/admin/my/notifications",
        }.get(notification.kind, "/console")
        lines.append(f"登录控制台查看：{settings.console_url.rstrip('/')}{target}")
    lines.append(f"此邮件由 {settings.brand_name} 系统自动发送，请勿直接回复。")
    return subject, "\n".join(lines)


@dataclass
class DeliveryRun:
    sent: int = 0
    failed: list[str] = field(default_factory=list)  # 放弃的 email_message.id
    retrying: int = 0
    skipped: int = 0


async def admin_emails(session: AsyncSession, org_id: object) -> list[str]:
    rows = await session.scalars(
        select(Member.email)
        .where(
            Member.customer_org_id == org_id,
            Member.role == MemberRole.ORG_ADMIN,
            Member.status == MemberStatus.ACTIVE,
            Member.email.is_not(None),
        )
        .order_by(Member.created_at)
    )
    return list(dict.fromkeys(e for e in rows if e))


async def deliver(
    sessionmaker: async_sessionmaker[AsyncSession],
    mailer: Mailer | None,
    settings: Settings,
    *,
    batch: int = 100,
    now: datetime | None = None,
) -> DeliveryRun:
    """投递到期的通知邮件（send-email 任务）。每封一个事务，多副本并发时 SKIP LOCKED 互不重复。"""
    now = now or datetime.now(UTC)
    run = DeliveryRun()
    for _ in range(batch):
        async with sessionmaker() as session, session.begin():
            message = await session.scalar(
                select(EmailMessage)
                .where(
                    EmailMessage.status == EmailStatus.PENDING.value,
                    EmailMessage.next_attempt_at <= now,
                )
                .order_by(EmailMessage.next_attempt_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if message is None:
                break
            await _deliver_one(session, message, mailer, settings, run, now)
    return run


async def _deliver_one(
    session: AsyncSession,
    message: EmailMessage,
    mailer: Mailer | None,
    settings: Settings,
    run: DeliveryRun,
    now: datetime,
) -> None:
    message.attempts += 1
    recipients = await admin_emails(session, message.customer_org_id)
    if mailer is None or not recipients:
        message.error = "邮件未配置" if mailer is None else "组织管理员都没有已验证的邮箱"
        message.status = EmailStatus.SKIPPED.value
        run.skipped += 1
        return
    message.recipients_masked = [mask_email(r) for r in recipients]
    notification = await session.get(CustomerNotification, message.notification_id)
    if notification is None:  # 外键保证存在；防御性处理
        message.error = "通知不存在"
        message.status = EmailStatus.SKIPPED.value
        run.skipped += 1
        return
    # 上次已送达或已被永久拒收的不再发；新增的管理员照发
    done = set(message.done_recipients)
    pending = [r for r in recipients if _digest(r) not in done]
    refused: Refused = {}
    if pending:
        subject, body = compose(settings, notification)
        try:
            refused = await mailer.send(pending, subject, body)
        except MailError as exc:
            message.error = str(exc)[:500]
            if exc.permanent or message.attempts >= settings.email_max_attempts:
                message.status = EmailStatus.FAILED.value
                run.failed.append(str(message.id))
                logger.error(
                    "email %s failed after %d attempts: %s", message.id, message.attempts, exc
                )
            else:
                message.next_attempt_at = now + timedelta(minutes=2**message.attempts)
                run.retrying += 1
            return
    temporary = {r: c for r, c in refused.items() if not 500 <= c < 600}
    permanent = [f"{mask_email(r)} {c}" for r, c in refused.items() if 500 <= c < 600]
    message.done_recipients = sorted(done | {_digest(r) for r in pending if r not in temporary})
    message.refused_masked = [*message.refused_masked, *permanent]
    if pending and len(refused) < len(pending):
        message.sent_at = now  # 至少送达了一位
    if temporary:
        waiting = "、".join(f"{mask_email(r)} {c}" for r, c in temporary.items())
        if message.attempts < settings.email_max_attempts:
            message.error = f"暂时被拒收，稍后重试：{waiting}"[:500]
            message.next_attempt_at = now + timedelta(minutes=2**message.attempts)
            run.retrying += 1
            return
        message.refused_masked = [*message.refused_masked, *waiting.split("、")]
    if message.refused_masked:
        message.error = f"收件人被拒收：{'、'.join(message.refused_masked)}"[:500]
        message.status = EmailStatus.FAILED.value
        run.failed.append(str(message.id))
        logger.error("email %s refused for some recipients", message.id)
        return
    message.status = EmailStatus.SENT.value
    message.error = None
    run.sent += 1
