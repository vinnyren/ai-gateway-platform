"""实名核验（方案 5.10、7.1）：客户组织管理员提交 → 本地校验 → 核验接口 → 结果写回组织。

- 核验接口 RealNameVerifier：已签约云厂商的实现待签约取得凭证后接入；未接入时（provider=manual）
  提交进入「待审核」，由合规人工审核（线下核对营业执照或身份证明）。模拟实现只在非生产环境可用。
- 证件号三种形态入库：脱敏串（展示）、HMAC 摘要（去重）、主密钥 AES-GCM 密文（监管调取时由合规
  解密，每次入审计）。审计与日志里只出现脱敏串。
- 同一证件只能为一个客户组织实名：防止一人多开组织套取赠送余额。撞上已实名的证件不调核验接口，
  直接记一条「已驳回」，同样计入每日次数，避免借此批量探测证件是否注册过。
- 每个组织 24 小时内最多提交 N 次（默认 5），核验按次计费，也限制撞库。
"""

import asyncio
import hashlib
import hmac
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.content_archive import KeyRing
from gw_domain.identity import (
    IdentityError,
    SubjectType,
    mask_id,
    normalize_name,
    validate_id,
)
from portal_api import audit, notifications
from portal_api.customer import load_org
from portal_api.models import (
    CustomerOrg,
    CustomerOrgStatus,
    KycStatus,
    KycSubmission,
    KycSubmissionStatus,
)
from portal_api.settings import Settings

logger = logging.getLogger("portal_api.kyc")

DUPLICATE_REASON = "该证件已用于其他客户组织的实名"


@dataclass(frozen=True)
class Subject:
    type: SubjectType
    name: str
    id_number: str
    legal_rep_name: str | None = None


@dataclass(frozen=True)
class Outcome:
    verified: bool
    reason: str = ""
    ref: str = ""


class VerifierUnavailable(RuntimeError):
    """核验接口超时或故障：提交转人工审核，不算驳回。"""


class RealNameVerifier(Protocol):
    name: str

    async def verify(self, subject: Subject) -> Outcome: ...


class SandboxVerifier:
    """模拟核验：本地校验已过即视为一致。名称含「不符」驳回，含「超时」模拟接口故障。"""

    name = "sandbox"

    async def verify(self, subject: Subject) -> Outcome:
        if "超时" in subject.name:
            raise VerifierUnavailable("sandbox timeout")
        ref = "SBX-" + hashlib.sha256(subject.id_number.encode()).hexdigest()[:12]
        if "不符" in subject.name:
            return Outcome(verified=False, reason="姓名与证件号不一致", ref=ref)
        return Outcome(verified=True, ref=ref)


def build_verifier(settings: Settings) -> RealNameVerifier | None:
    """provider=manual（默认）返回 None：全部人工审核。"""
    if settings.kyc_provider == "manual":
        return None
    if settings.kyc_provider == "sandbox":
        if settings.env == "prod":
            raise ValueError("sandbox real-name verifier is not allowed in prod")
        return SandboxVerifier()
    raise ValueError(f"unknown real-name provider {settings.kyc_provider!r}")


class Vault:
    """证件号的摘要与加解密。摘要密钥与主密钥分开：轮换主密钥不影响去重。"""

    def __init__(self, ring: KeyRing, digest_key: bytes) -> None:
        if len(digest_key) < 32:
            raise ValueError("real-name digest key must be at least 32 bytes")
        self._ring = ring
        self._digest_key = digest_key

    @classmethod
    def from_settings(cls, settings: Settings) -> "Vault | None":
        kek = settings.kyc_kek.get_secret_value()
        digest_key = settings.kyc_digest_key.get_secret_value()
        if not kek or not digest_key:
            return None
        return cls(KeyRing.parse(kek), digest_key.encode())

    def digest(self, subject_type: SubjectType, number: str) -> str:
        message = f"{subject_type.value}:{number}".encode()
        return hmac.new(self._digest_key, message, hashlib.sha256).hexdigest()

    def seal(self, submission_id: uuid.UUID, number: str) -> tuple[str, bytes]:
        return self._ring.wrap(number.encode(), f"kyc/{submission_id}")

    def open(self, row: KycSubmission) -> str:
        return self._ring.unwrap(row.id_kek, row.id_sealed, f"kyc/{row.id}").decode()


def submission_state(row: KycSubmission, org: CustomerOrg | None = None) -> dict[str, Any]:
    state: dict[str, Any] = {
        "customer_org_id": row.customer_org_id,
        "subject_type": row.subject_type,
        "subject_name": row.subject_name,
        "id_masked": row.id_masked,
        "status": row.status,
        "provider": row.provider,
        "reason": row.reason,
    }
    if org is not None:
        state["org_kyc_status"] = org.kyc_status
    return state


def parse_subject(
    subject_type: SubjectType, name: str, id_number: str, legal_rep_name: str | None
) -> Subject:
    try:
        if subject_type == SubjectType.INDIVIDUAL:
            if legal_rep_name:
                raise IdentityError("个人实名不填法定代表人")
            return Subject(
                subject_type, normalize_name(name, max_len=30), validate_id(subject_type, id_number)
            )
        if not legal_rep_name:
            raise IdentityError("企业实名须填写法定代表人姓名")
        return Subject(
            subject_type,
            normalize_name(name, max_len=100),
            validate_id(subject_type, id_number),
            normalize_name(legal_rep_name, max_len=30),
        )
    except IdentityError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


_ORG_KYC = {
    KycSubmissionStatus.PENDING: KycStatus.PENDING,
    KycSubmissionStatus.VERIFIED: KycStatus.VERIFIED,
    KycSubmissionStatus.REJECTED: KycStatus.REJECTED,
}


async def _settle(
    session: AsyncSession,
    org: CustomerOrg,
    row: KycSubmission,
    new_status: KycSubmissionStatus,
    reason: str,
) -> None:
    """写结果；同一证件被另一组织抢先实名（唯一索引冲突）时改为驳回。

    先把此前的改动写出去，再开保存点、在保存点内改状态：begin_nested 进入时会先 flush，
    若在进入前改状态，唯一索引冲突会发生在保存点之外，整个事务作废。
    """
    await session.flush()
    try:
        async with session.begin_nested():
            row.status = new_status
            row.reason = reason
            await session.flush()
    except IntegrityError:
        # 回滚保存点会让本行过期；异步会话里不能懒加载，先显式刷新
        await session.refresh(row)
        row.status = KycSubmissionStatus.REJECTED
        row.reason = DUPLICATE_REASON
        await session.flush()
    org.kyc_status = _ORG_KYC[row.status]


async def submit(
    session: AsyncSession,
    vault: Vault,
    verifier: RealNameVerifier | None,
    actor: audit.Actor,
    org_id: uuid.UUID,
    subject: Subject,
    *,
    daily_limit: int,
    timeout_s: float,
) -> KycSubmission:
    """在调用方事务内提交并（如可）同步核验；调用方提交。核验期间持有组织行锁。"""
    org = await load_org(session, org_id, lock=True)
    if org.status == CustomerOrgStatus.CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, "customer org is closed")
    if org.kyc_status == KycStatus.VERIFIED:
        raise HTTPException(status.HTTP_409_CONFLICT, "real-name verification is already complete")
    if org.kyc_status == KycStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "a submission is under review")
    since = datetime.now(UTC) - timedelta(hours=24)
    recent = await session.scalar(
        select(func.count())
        .select_from(KycSubmission)
        .where(KycSubmission.customer_org_id == org.id, KycSubmission.created_at >= since)
    )
    if (recent or 0) >= daily_limit:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many submissions today")

    digest = vault.digest(subject.type, subject.id_number)
    row_id = uuid.uuid4()
    kek_id, sealed = vault.seal(row_id, subject.id_number)
    row = KycSubmission(
        id=row_id,
        customer_org_id=org.id,
        subject_type=subject.type,
        subject_name=subject.name,
        legal_rep_name=subject.legal_rep_name,
        id_masked=mask_id(subject.id_number),
        id_digest=digest,
        id_kek=kek_id,
        id_sealed=sealed,
        status=KycSubmissionStatus.PENDING,
        provider=verifier.name if verifier else "manual",
        submitted_by=actor.subject,
    )
    taken = await session.scalar(
        select(KycSubmission.id).where(
            KycSubmission.id_digest == digest,
            KycSubmission.status == KycSubmissionStatus.VERIFIED,
        )
    )
    if taken is not None:
        row.status = KycSubmissionStatus.REJECTED
        row.reason = DUPLICATE_REASON
        row.decided_at = datetime.now(UTC)
        session.add(row)
        await session.flush()
        org.kyc_status = KycStatus.REJECTED
    else:
        session.add(row)
        await session.flush()
        outcome: Outcome | None = None
        if verifier is not None:
            try:
                outcome = await asyncio.wait_for(verifier.verify(subject), timeout_s)
            except (VerifierUnavailable, TimeoutError):
                logger.warning(
                    "real-name verifier unavailable; submission %s goes to review", row.id
                )
        if outcome is None:
            org.kyc_status = KycStatus.PENDING
        else:
            row.provider_ref = outcome.ref[:100]
            row.decided_at = datetime.now(UTC)
            await _settle(
                session,
                org,
                row,
                KycSubmissionStatus.VERIFIED if outcome.verified else KycSubmissionStatus.REJECTED,
                outcome.reason[:200],
            )
    await audit.append(
        session,
        actor,
        "kyc.submit",
        "kyc_submission",
        str(row.id),
        after=submission_state(row, org),
    )
    return row


async def decide(
    session: AsyncSession,
    actor: audit.Actor,
    submission_id: uuid.UUID,
    approve: bool,
    reason: str,
    note: str,
) -> KycSubmission:
    """合规人工审核一条待审核的提交；调用方提交。"""
    row = await session.get(KycSubmission, submission_id, with_for_update=True)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "submission not found")
    if row.status != KycSubmissionStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, f"submission is {row.status}")
    if not approve and not reason:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "reason is required to reject")
    org = await load_org(session, row.customer_org_id, lock=True)
    before = submission_state(row, org)
    row.decided_by = actor.subject
    row.decided_at = datetime.now(UTC)
    await _settle(
        session,
        org,
        row,
        KycSubmissionStatus.VERIFIED if approve else KycSubmissionStatus.REJECTED,
        reason[:200],
    )
    await audit.append(
        session,
        actor,
        "kyc.decide",
        "kyc_submission",
        str(row.id),
        before=before,
        after=submission_state(row, org),
        note=note,
    )
    # 人工审核的结果是异步的，通知组织；自动核验的结果提交当时就返回给了提交人
    if org.kyc_status == KycStatus.VERIFIED:
        await notifications.notify(session, org, "kyc_verified", {})
    else:
        await notifications.notify(
            session, org, "kyc_rejected", {"reason": row.reason or "资料未通过审核"}
        )
    return row


async def reveal(
    session: AsyncSession, vault: Vault, actor: audit.Actor, submission_id: uuid.UUID, note: str
) -> tuple[KycSubmission, str]:
    """解密证件号（监管调取、人工审核核对）。每次入审计；调用方提交。"""
    row = await session.get(KycSubmission, submission_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "submission not found")
    number = vault.open(row)
    await audit.append(
        session,
        actor,
        "kyc.reveal",
        "kyc_submission",
        str(row.id),
        after={"id_masked": row.id_masked},
        note=note,
    )
    return row, number
