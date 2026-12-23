"""门户短信（白牌交付，方案 5.14）：联系手机验证码、业务通知发件箱、发送记录。

发送走 gw_sms（dromara/sms4j 的 Python 移植，Apache-2.0）：多厂商按权重轮询、失败切换，
单号码每日／每分钟限额与黑名单计数放在门户库（PgDao），不另依赖 Valkey。

通知与业务状态在同一事务里写进 sms_message（发件箱），由 send-sms 定时任务投递；
厂商故障不影响出账、停用、冻结本身。验证码同步发送（用户在等），只记结果不记验证码。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_sms import (
    Blacklist,
    Limits,
    ParamValidator,
    Restricted,
    SmsError,
    SmsGateway,
    SmsRateLimited,
    SmsResponse,
    is_valid_phone,
    mask_phone,
    normalize_phone,
)
from portal_api import audit
from portal_api.models import (
    CustomerOrg,
    PhoneVerification,
    SmsCounter,
    SmsMessage,
    SmsSetMember,
    SmsStatus,
)
from portal_api.settings import Settings

logger = logging.getLogger("portal_api.sms")

SYSTEM_ACTOR = audit.Actor(subject="system:sms", realm="system")

# 业务模板名 → 变量名（按顺序；腾讯云、华为云按位置填模板变量，报备模板时按此顺序）。
# 部署手册 docs/deploy/whitelabel.md 列出每个模板的建议文案
TEMPLATES: dict[str, tuple[str, ...]] = {
    "verify_code": ("code", "minutes"),
    "statement_issued": ("org", "period", "amount", "due_date"),
    "overdue_suspended": ("org",),
    "frozen": ("org",),
    "top_up_credited": ("org", "amount"),
    "usage_risk": ("org", "level", "subject"),
    "balance_low": ("org", "balance", "threshold"),
    "credit_near_limit": ("org", "used", "limit"),
    "plan_expiring": ("org", "plan", "expires_on"),
    "kyc_verified": ("org",),
    "kyc_rejected": ("org",),
}
# 后加的通知：部署没有为它报备厂商模板（短信配置 templates 里没有这个名字）时不发短信、
# 记为 skipped，站内信与邮件照发。早期的几种是上线必报的模板，缺了照常按厂商失败重试告警
OPTIONAL_TEMPLATES = frozenset(
    {
        "top_up_credited",
        "usage_risk",
        "balance_low",
        "credit_near_limit",
        "plan_expiring",
        "kyc_verified",
        "kyc_rejected",
    }
)


# ---- 厂商与拦截器 ----


class PgDao:
    """gw_sms.SmsDao 的 PostgreSQL 实现：每次操作独立短事务，计数立即生效、不随业务事务回滚。"""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def incr(self, key: str, ttl_seconds: int) -> int:
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=ttl_seconds)
        stmt = insert(SmsCounter).values(key=key, value=1, expires_at=expires)
        expired = SmsCounter.expires_at <= now
        upsert = stmt.on_conflict_do_update(
            index_elements=[SmsCounter.key],
            set_={
                "value": case((expired, 1), else_=SmsCounter.value + 1),
                "expires_at": case((expired, expires), else_=SmsCounter.expires_at),
            },
        ).returning(SmsCounter.value)
        async with self._sm() as session, session.begin():
            return int((await session.execute(upsert)).scalar_one())

    async def decr(self, key: str) -> None:
        async with self._sm() as session, session.begin():
            await session.execute(
                update(SmsCounter).where(SmsCounter.key == key).values(value=SmsCounter.value - 1)
            )
            await session.execute(
                delete(SmsCounter).where(SmsCounter.key == key, SmsCounter.value <= 0)
            )

    async def is_member(self, key: str, value: str) -> bool:
        async with self._sm() as session:
            found = await session.get(SmsSetMember, (key, value))
            return found is not None

    async def add_members(self, key: str, values: Iterable[str]) -> None:
        rows = [{"key": key, "value": v} for v in values]
        if rows:
            async with self._sm() as session, session.begin():
                await session.execute(insert(SmsSetMember).values(rows).on_conflict_do_nothing())

    async def remove_members(self, key: str, values: Iterable[str]) -> None:
        values = list(values)
        if values:
            async with self._sm() as session, session.begin():
                await session.execute(
                    delete(SmsSetMember).where(
                        SmsSetMember.key == key, SmsSetMember.value.in_(values)
                    )
                )


def supplier_specs(settings: Settings) -> list[dict[str, Any]]:
    raw = settings.sms_suppliers.get_secret_value().strip()
    if not raw:
        if settings.env == "prod":
            return []
        # 开发与测试：不真发，只记日志
        return [{"supplier": "memory", "config_id": "memory", "template_id": "verify_code"}]
    specs = json.loads(raw)
    if not isinstance(specs, list) or not all(isinstance(s, dict) for s in specs):
        raise ValueError("PORTAL_SMS_SUPPLIERS 须为 JSON 数组")
    if settings.env == "prod" and any(s.get("supplier") == "memory" for s in specs):
        raise ValueError("生产环境不能使用 memory 短信厂商")
    return specs


@dataclass
class Sms:
    """门户里的短信出口：gateway 为 None 表示未配置短信厂商。"""

    gateway: SmsGateway | None
    blacklist: Blacklist
    settings: Settings

    @classmethod
    def create(cls, settings: Settings, sessionmaker: async_sessionmaker[AsyncSession]) -> Sms:
        dao = PgDao(sessionmaker)
        blacklist = Blacklist(dao)
        specs = supplier_specs(settings)
        gateway = (
            SmsGateway.from_config(
                specs,
                [
                    ParamValidator(),
                    blacklist,
                    Restricted(
                        dao,
                        Limits(
                            per_day=settings.sms_daily_limit, per_minute=settings.sms_minute_limit
                        ),
                    ),
                ],
            )
            if specs
            else None
        )
        return cls(gateway, blacklist, settings)

    def has_template(self, template: str) -> bool:
        """有没有哪家厂商为这个业务模板名报备了模板 ID。"""
        return self.gateway is not None and any(
            template in blend.config.templates for blend in self.gateway.blends()
        )

    async def aclose(self) -> None:
        if self.gateway is not None:
            await self.gateway.aclose()


def yuan(micros: int) -> str:
    """微元 → 元（两位小数，向零截断），用于短信正文。"""
    return f"{Decimal(micros) / Decimal(1_000_000):.2f}"


def _params(template: str, values: dict[str, str]) -> dict[str, str]:
    """按 TEMPLATES 的顺序排好变量（腾讯云、华为云按位置取值）。"""
    names = TEMPLATES[template]
    missing = [n for n in names if n not in values]
    if missing:
        raise ValueError(f"短信模板 {template} 缺少变量：{', '.join(missing)}")
    return {n: str(values[n]) for n in names}


# ---- 通知发件箱 ----


async def notify(
    session: AsyncSession, org: CustomerOrg, template: str, values: dict[str, str]
) -> SmsMessage | None:
    """在调用方的事务里写一条待发通知；组织没有已验证的联系手机则不发。"""
    if not (org.contact_phone and org.contact_phone_verified_at):
        return None
    message = SmsMessage(
        customer_org_id=org.id,
        template=template,
        phone=org.contact_phone,
        phone_masked=mask_phone(org.contact_phone),
        params=_params(template, {"org": org.name, **values}),
        status=SmsStatus.PENDING.value,
        attempts=0,
    )
    session.add(message)
    await session.flush()
    return message


@dataclass
class DeliveryRun:
    sent: int = 0
    failed: list[str] = field(default_factory=list)  # 重试用尽的 sms_message.id
    retrying: int = 0
    skipped: int = 0


def _finish(message: SmsMessage, state: SmsStatus) -> None:
    message.status = state.value
    # 终态后不再需要明文号码
    message.phone = None


async def deliver(
    sessionmaker: async_sessionmaker[AsyncSession],
    sms: Sms,
    *,
    batch: int = 100,
    now: datetime | None = None,
) -> DeliveryRun:
    """投递到期的待发通知（send-sms 任务）。每条一个事务，多副本并发时 SKIP LOCKED 互不重复。"""
    now = now or datetime.now(UTC)
    run = DeliveryRun()
    for _ in range(batch):
        async with sessionmaker() as session, session.begin():
            message = await session.scalar(
                select(SmsMessage)
                .where(
                    SmsMessage.status == SmsStatus.PENDING.value,
                    SmsMessage.next_attempt_at <= now,
                )
                .order_by(SmsMessage.next_attempt_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if message is None:
                break
            await _deliver_one(session, message, sms, run, now)
    return run


def _diagnostic(response: SmsResponse) -> str:
    """失败原因只记厂商与业务码：厂商原始应答可能带完整号码（如腾讯云 SendStatusSet）。"""
    return f"{response.config_id or '-'}: {response.code or 'error'}"[:500]


async def _deliver_one(
    session: AsyncSession, message: SmsMessage, sms: Sms, run: DeliveryRun, now: datetime
) -> None:
    message.attempts += 1
    # 投递时按组织当前已验证的联系手机发：排队期间换了号码，不能发给旧号码
    org = await session.get(CustomerOrg, message.customer_org_id)
    phone = org.contact_phone if org is not None and org.contact_phone_verified_at else None
    if sms.gateway is None or not phone:
        message.error = "短信未配置" if sms.gateway is None else "没有已验证的联系手机"
        _finish(message, SmsStatus.SKIPPED)
        run.skipped += 1
        return
    if message.template in OPTIONAL_TEMPLATES and not sms.has_template(message.template):
        message.error = f"未报备短信模板 {message.template}"
        _finish(message, SmsStatus.SKIPPED)
        run.skipped += 1
        return
    if phone != message.phone:
        message.phone, message.phone_masked = phone, mask_phone(phone)
    try:
        # params 存在 JSONB 里，键序不保证；腾讯云、华为云按位置取值，发送前按模板重排
        params = _params(message.template, message.params)
        response = await sms.gateway.send(phone, message.template, params)
    except SmsRateLimited as exc:  # 超出单号码限额：不算一次尝试，到点再发
        message.attempts -= 1
        message.error = str(exc)[:500]
        message.next_attempt_at = now + timedelta(seconds=exc.retry_after)
        run.retrying += 1
        return
    except (SmsError, ValueError) as exc:  # 黑名单、号码不合法、模板变量缺失：不重试
        message.error = str(exc)[:500]
        _finish(message, SmsStatus.SKIPPED)
        run.skipped += 1
        return
    message.config_id = response.config_id or None
    message.result_code = response.code
    if response.success:
        message.sent_at = now
        message.error = None
        _finish(message, SmsStatus.SENT)
        run.sent += 1
    elif message.attempts >= sms.settings.sms_max_attempts:
        message.error = _diagnostic(response)
        _finish(message, SmsStatus.FAILED)
        run.failed.append(str(message.id))
        logger.error("sms %s failed after %d attempts", message.id, message.attempts)
    else:
        message.error = _diagnostic(response)
        message.next_attempt_at = now + timedelta(minutes=2**message.attempts)
        run.retrying += 1


async def prune_counters(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
    async with sessionmaker() as session, session.begin():
        result = await session.execute(
            delete(SmsCounter).where(SmsCounter.expires_at <= datetime.now(UTC))
        )
        return int(getattr(result, "rowcount", 0) or 0)


# ---- 联系手机验证码 ----


def _digest(verification_id: uuid.UUID, code: str) -> str:
    return hashlib.sha256(f"{verification_id}:{code}".encode()).hexdigest()


async def send_code(
    session: AsyncSession, sms: Sms, org: CustomerOrg, phone: str, actor: audit.Actor
) -> PhoneVerification:
    """给待验证的号码发验证码。调用方提交事务（验证记录与发送记录一起落库）。"""
    phone = normalize_phone(phone)
    if not is_valid_phone(phone):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid phone number")
    if sms.gateway is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "sms is not configured")
    settings = sms.settings
    code = f"{secrets.randbelow(1_000_000):06d}"
    verification = PhoneVerification(
        id=uuid.uuid4(),
        customer_org_id=org.id,
        phone=phone,
        expires_at=datetime.now(UTC) + timedelta(seconds=settings.sms_code_ttl_s),
        attempts=0,
    )
    verification.code_digest = _digest(verification.id, code)
    params = _params("verify_code", {"code": code, "minutes": str(settings.sms_code_ttl_s // 60)})
    record = SmsMessage(
        customer_org_id=org.id,
        template="verify_code",
        phone=None,
        phone_masked=mask_phone(phone),
        params={"code": "******", "minutes": params["minutes"]},
        attempts=1,
    )
    try:
        response = await sms.gateway.send(phone, "verify_code", params)
    except SmsError as exc:
        record.status, record.error = SmsStatus.SKIPPED.value, str(exc)[:500]
        session.add(record)
        await session.commit()
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    record.config_id, record.result_code = response.config_id or None, response.code
    if not response.success:
        record.status, record.error = SmsStatus.FAILED.value, _diagnostic(response)
        session.add(record)
        await session.commit()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "sms delivery failed")
    record.status, record.sent_at = SmsStatus.SENT.value, datetime.now(UTC)
    # 同一组织之前未用的验证码作废，只认最新一条
    await session.execute(
        update(PhoneVerification)
        .where(
            PhoneVerification.customer_org_id == org.id,
            PhoneVerification.consumed_at.is_(None),
        )
        .values(expires_at=func.least(PhoneVerification.expires_at, func.now()))
    )
    session.add_all([record, verification])
    await audit.append(
        session,
        actor,
        "customer_org.contact_phone_code",
        "customer_org",
        str(org.id),
        after={"phone": mask_phone(phone), "config_id": response.config_id},
    )
    return verification


async def verify_code(
    session: AsyncSession,
    org: CustomerOrg,
    phone: str,
    code: str,
    actor: audit.Actor,
    *,
    max_attempts: int,
) -> CustomerOrg:
    """核对验证码，通过则把号码设为组织联系手机。调用方已锁组织行并负责提交。"""
    phone = normalize_phone(phone)
    verification = await session.scalar(
        select(PhoneVerification)
        .where(
            PhoneVerification.customer_org_id == org.id,
            PhoneVerification.phone == phone,
            PhoneVerification.consumed_at.is_(None),
            PhoneVerification.expires_at > func.now(),
        )
        .order_by(PhoneVerification.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if verification is None or verification.attempts >= max_attempts:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "code expired or not requested")
    verification.attempts += 1
    if not hmac.compare_digest(verification.code_digest, _digest(verification.id, code.strip())):
        await session.commit()  # 错误次数要落库
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "wrong code")
    verification.consumed_at = datetime.now(UTC)
    before = {"contact_phone": org.contact_phone_masked}
    org.contact_phone = phone
    org.contact_phone_verified_at = verification.consumed_at
    await session.flush()
    await audit.append(
        session,
        actor,
        "customer_org.contact_phone_set",
        "customer_org",
        str(org.id),
        before=before,
        after={"contact_phone": org.contact_phone_masked},
    )
    return org
