"""值班人姓名只用于匹配部署方维护的邮箱目录，收件地址不会来自请求。"""

from datetime import UTC, datetime, timedelta
from email.errors import HeaderParseError
from email.headerregistry import Address

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from portal_api import run_center
from portal_api.notifications import DeliveryRun, Mailer, MailError
from portal_api.settings import Settings


def recipients(settings: Settings) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, email in settings.duty_mailboxes.items():
        try:
            address = Address(addr_spec=email)
        except (ValueError, HeaderParseError):
            continue
        if email.isascii() and address.username and address.domain and address.addr_spec == email:
            result[name] = email
    return result


async def deliver(
    factory: async_sessionmaker[AsyncSession],
    mailer: Mailer | None,
    settings: Settings,
    *,
    batch: int = 100,
    now: datetime | None = None,
) -> DeliveryRun:
    now = now or datetime.now(UTC)
    run = DeliveryRun()
    allowed = recipients(settings)
    for _ in range(batch):
        async with factory.begin() as session:
            row = (
                await session.execute(
                    text("""
                    SELECT id,level,recipient,source,summary,attempts FROM duty_receipt
                    WHERE mail_status='pending' AND next_attempt_at<=:now
                    ORDER BY next_attempt_at,id LIMIT 1 FOR UPDATE SKIP LOCKED
                """),
                    {"now": now},
                )
            ).first()
            if not row:
                break
            email = allowed.get(row.recipient)
            error = None
            retry = None
            sent = None
            attempts = row.attempts
            visible = row.source in {"drill", "supply", "team_budget"} or run_center.visible(
                row.source, settings.internal_control_enabled
            )
            if not mailer or not email or not visible:
                error = "邮件未配置" if not mailer else "值班人未登记邮箱"
                if not visible:
                    error = "当前部署未启用此任务"
                status = "skipped"
                run.skipped += 1
            else:
                attempts += 1
                try:
                    refused = await mailer.send(
                        [email],
                        f"[{settings.brand_name}] {row.level} 值班通知 #{row.id}",
                        f"{row.source} · {row.summary}\n请登录运行中心核验回执 #{row.id}。",
                    )
                    if refused:
                        code = next(iter(refused.values()))
                        raise MailError(f"SMTP {code}", permanent=500 <= code < 600)
                except MailError as exc:
                    error = str(exc)[:100]
                    if exc.permanent or attempts >= settings.email_max_attempts:
                        status = "failed"
                        run.failed.append(f"duty-{row.id}")
                    else:
                        status = "pending"
                        retry = now + timedelta(minutes=2**attempts)
                        run.retrying += 1
                else:
                    status = "sent"
                    sent = now
                    run.sent += 1
            await session.execute(
                text("""
                UPDATE duty_receipt SET mail_status=:status,attempts=:attempts,
                    mail_error=:error,next_attempt_at=:retry,sent_at=:sent WHERE id=:id
            """),
                dict(
                    status=status, attempts=attempts, error=error, retry=retry, sent=sent, id=row.id
                ),
            )
    return run
