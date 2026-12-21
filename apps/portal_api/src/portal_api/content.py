"""调用内容留存（方案 5.13、ADR-0004、ADR-0016）的门户侧：开关、调阅、加密销毁。

内容由 LiteLLM 插件入队、portal_worker 加密写入对象存储；门户负责：
- 部门留存开关：只能经审批修改，投影为 LiteLLM team metadata.retain_content
- 调阅：合规人员发起、另一人复核；批准后仅发起人可在时限内读取，每次读取都入审计
- 加密销毁：留存期满的「主体 × 日」先销毁数据密钥（内容即不可恢复），再删除对象，均入审计

加密格式、对象键与 content_key 表的约定见 gw_contracts.content_archive。
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.content_archive import (
    ContentKeyStore,
    ObjectStore,
    content_key,
    day_prefix,
    object_key,
    unseal,
)
from gw_contracts.events import ContentRecord, PrincipalKind
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_contracts.retention_hold import protected
from portal_api import audit
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.models import Approval, ApprovalStatus, CustomerOrg, CustomerOrgStatus, Department
from portal_api.projection import project_customer_org, project_department

logger = logging.getLogger("portal_api.content")

RETENTION_MONTHS = 6
# 批准后发起人可读取内容的时限
ACCESS_WINDOW = timedelta(hours=24)
# 销毁后在此窗口内每次运行都复查对象是否残留（须大于 shred-content 的运行间隔）
REPURGE_WINDOW = timedelta(days=2)

SYSTEM_ACTOR = audit.Actor(subject="system:content", realm="system")


@dataclass(frozen=True, slots=True)
class ContentArchive:
    keys: ContentKeyStore
    objects: ObjectStore


# ---------- 部门留存开关 ----------


class RetentionChange(BaseModel):
    retain: bool
    sample_percent: int | None = Field(None, ge=1, le=100, strict=True)


def _retention_values(department: Department) -> dict[str, Any]:
    values: dict[str, Any] = {"retain_content": department.retain_content}
    if department.content_sample_percent != 100:
        values["content_sample_percent"] = department.content_sample_percent
    return values


async def _load_department(
    session: AsyncSession, target_id: str, *, lock: bool = False
) -> Department:
    department = await session.get(
        Department, uuid.UUID(target_id), with_for_update=lock, populate_existing=lock
    )
    if department is None:
        raise ApprovalError(404, "department not found")
    return department


async def _retention_snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    return _retention_values(await _load_department(session, target_id))


async def _retention_apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    target_id = approval.target_id
    assert isinstance(payload, RetentionChange)
    department = await _load_department(session, target_id, lock=True)
    before = _retention_values(department)
    department.retain_content = payload.retain
    if payload.retain and payload.sample_percent is not None:
        department.content_sample_percent = payload.sample_percent
    return before, _retention_values(department)


async def _retention_project(session: AsyncSession, litellm: LiteLLMAdmin, target_id: str) -> None:
    # 与预算一样持部门行锁投影，较旧的状态不会覆盖较新的状态
    await project_department(litellm, await _load_department(session, target_id, lock=True))


DEPARTMENT_CONTENT_RETENTION = register(
    ApprovalKind(
        type="department_content_retention",
        target_type="department",
        payload_model=RetentionChange,
        submit_permission=("content_retention", "request"),
        decide_permission=("content_retention", "approve"),
        snapshot=_retention_snapshot,
        apply=_retention_apply,
        project=_retention_project,
        department_of=uuid.UUID,
    )
)


# ---------- 调阅 ----------


class AccessPurpose(StrEnum):
    """方案 5.13：仅三类场景可调阅。"""

    REGULATOR = "regulator"  # 监管调取
    MODERATION_REVIEW = "moderation_review"  # 内容安全复核
    OWNER_REQUEST = "owner_request"  # 主体本人申请


class AccessRequest(BaseModel):
    purpose: AccessPurpose
    allow_export: bool = False


@dataclass(frozen=True, slots=True)
class ContentRef:
    """调阅目标：部门某日的一次调用。审批单 target_id 写作 ``部门 id/日期/call_id``。"""

    department_id: uuid.UUID
    day: date
    call_id: str

    @classmethod
    def parse(cls, target_id: str) -> "ContentRef":
        try:
            department, day, call_id = target_id.split("/")
            return cls(uuid.UUID(department), date.fromisoformat(day), call_id)
        except ValueError as exc:
            raise ApprovalError(422, "invalid content reference") from exc

    def __str__(self) -> str:
        return f"{self.department_id}/{self.day.isoformat()}/{self.call_id}"

    @property
    def object_key(self) -> str:
        return object_key(PrincipalKind.DEPARTMENT, str(self.department_id), self.day, self.call_id)


async def _key_state(session: AsyncSession, ref: ContentRef) -> str:
    row = (
        await session.execute(
            select(content_key.c.destroyed_at).where(
                content_key.c.principal_kind == PrincipalKind.DEPARTMENT.value,
                content_key.c.principal_id == str(ref.department_id),
                content_key.c.day == ref.day,
            )
        )
    ).first()
    if row is None:
        return "missing"
    return "destroyed" if row.destroyed_at is not None else "active"


async def _require_retained(session: AsyncSession, ref: ContentRef) -> None:
    state = await _key_state(session, ref)
    if state == "missing":
        raise ApprovalError(404, "no content retained for this department and day")
    if state == "destroyed":
        raise ApprovalError(410, "content for this day has been destroyed")


async def _access_snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    ref = ContentRef.parse(target_id)
    await _require_retained(session, ref)
    return {"object_key": ref.object_key, "key_state": "active"}


async def _access_apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    target_id = approval.target_id
    # 门户状态不变；复核时再确认内容尚未被加密销毁
    ref = ContentRef.parse(target_id)
    await _require_retained(session, ref)
    return {"access": None}, {
        "access": "granted",
        "window_hours": ACCESS_WINDOW.total_seconds() / 3600,
    }


async def _no_projection(session: AsyncSession, litellm: LiteLLMAdmin, target_id: str) -> None:
    return None


CONTENT_ACCESS = register(
    ApprovalKind(
        type="content_access",
        target_type="content",
        payload_model=AccessRequest,
        submit_permission=("content", "request_access"),
        decide_permission=("content", "approve_access"),
        snapshot=_access_snapshot,
        apply=_access_apply,
        project=_no_projection,
        department_of=lambda target_id: ContentRef.parse(target_id).department_id,
    )
)


class ContentAccessError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


async def read_granted(
    session: AsyncSession,
    archive: ContentArchive,
    actor: audit.Actor,
    approval_id: uuid.UUID,
    now: datetime | None = None,
) -> ContentRecord:
    """发起人在时限内读取已批准调阅的内容。读取先入审计并提交，审计失败则不返回内容。"""
    now = now or datetime.now(UTC)
    approval = await session.get(Approval, approval_id)
    if approval is None or approval.type != CONTENT_ACCESS.type:
        raise ContentAccessError(404, "content access approval not found")
    if approval.maker != actor.subject:
        raise ContentAccessError(403, "only the requester can read granted content")
    if approval.status not in (ApprovalStatus.APPROVED, ApprovalStatus.APPLIED):
        raise ContentAccessError(409, f"approval is {approval.status}")
    if approval.decided_at is None or now > approval.decided_at + ACCESS_WINDOW:
        raise ContentAccessError(410, "access window has expired")

    ref = ContentRef.parse(approval.target_id)
    dek = await archive.keys.data_key(
        PrincipalKind.DEPARTMENT, str(ref.department_id), ref.day, create=False
    )
    if dek is None:
        raise ContentAccessError(410, "content for this day has been destroyed")
    blob = await archive.objects.get(ref.object_key)
    if blob is None:
        raise ContentAccessError(404, "content object not found")
    record = unseal(dek, ref.object_key, blob)
    if (
        record.principal_kind != PrincipalKind.DEPARTMENT
        or record.principal_id != str(ref.department_id)
        or record.call_id != ref.call_id
        or approval.department_id != ref.department_id
    ):
        raise ContentAccessError(403, "归档对象与授权范围不符")

    await audit.append(
        session,
        actor,
        "content.read",
        "content",
        str(ref),
        after={"approval_id": str(approval.id), "purpose": approval.payload.get("purpose")},
        note=f"approval {approval.id}",
    )
    await session.commit()
    return record


# ---------- 加密销毁 ----------


def retention_cutoff(today: date, months: int = RETENTION_MONTHS) -> date:
    """早于该日期的内容已过留存期。按自然月回退，月末对齐到目标月最后一天。"""
    month_index = today.year * 12 + today.month - 1 - months
    year, month = divmod(month_index, 12)
    month += 1
    for day in range(today.day, 0, -1):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    raise AssertionError("unreachable")


@dataclass(frozen=True, slots=True)
class ShredReport:
    destroyed: int
    purged_objects: int
    purged_days: int
    purge_failures: int = 0
    held_days: int = 0


async def shred_expired(
    sessionmaker: async_sessionmaker[AsyncSession],
    objects: ObjectStore,
    today: date | None = None,
    months: int = RETENTION_MONTHS,
    *,
    principal_id: str | None = None,
    note: str | None = None,
) -> ShredReport:
    """先销毁过期数据密钥（每个「主体 × 日」一个事务并入审计），再删除对应对象。

    principal_id 只销毁该主体的密钥（演练用，配合把 today 设到未来）；note 写入审计。

    两步都幂等：删除对象失败的日期 purged_at 仍为空，下次运行继续删除；
    销毁后 REPURGE_WINDOW 内的日期每次运行都复查，清掉销毁前后迟到写入的对象。
    """
    if months < 1:
        raise ValueError("内容留存期限须为正")
    scope = principal_id
    cutoff = retention_cutoff(today or datetime.now(UTC).date(), months)
    async with sessionmaker() as session:
        expired = (
            await session.execute(
                select(content_key.c.principal_kind, content_key.c.principal_id, content_key.c.day)
                .where(
                    content_key.c.day < cutoff,
                    content_key.c.destroyed_at.is_(None),
                    *([content_key.c.principal_id == principal_id] if principal_id else []),
                )
                .order_by(content_key.c.day)
            )
        ).all()

    destroyed = held = failures = 0
    for kind, principal_id, day in expired:
        where = (
            (content_key.c.principal_kind == kind)
            & (content_key.c.principal_id == principal_id)
            & (content_key.c.day == day)
        )
        async with sessionmaker() as session, session.begin():
            if await protected(session, kind, principal_id, day):
                held += 1
                continue
            row = (
                await session.execute(
                    select(content_key.c.destroyed_at).where(where).with_for_update()
                )
            ).first()
            if row is None or row.destroyed_at is not None:
                continue
            await session.execute(
                content_key.update()
                .where(where)
                .values(wrapped_dek=None, destroyed_at=datetime.now(UTC))
            )
            await audit.append(
                session,
                SYSTEM_ACTOR,
                "content_key.destroy",
                "content_key",
                day_prefix(kind, principal_id, day).rstrip("/"),
                after={"retention_months": months, "cutoff": cutoff.isoformat()},
                note=note,
            )
            destroyed += 1

    # 销毁后不久的日期要再扫一遍：worker 缓存 DEK 最多 10 分钟，销毁前后在途或迟到的写入
    # 可能在首次删除之后又落下对象（无法解密，但不应残留）。窗口须大于本任务的运行间隔
    revisit_since = datetime.now(UTC) - REPURGE_WINDOW
    async with sessionmaker() as session:
        unpurged = (
            await session.execute(
                select(
                    content_key.c.principal_kind,
                    content_key.c.principal_id,
                    content_key.c.day,
                    content_key.c.purged_at,
                )
                .where(
                    content_key.c.destroyed_at.is_not(None),
                    *([content_key.c.principal_id == scope] if scope else []),
                    content_key.c.purged_at.is_(None)
                    | (content_key.c.destroyed_at > revisit_since),
                )
                .order_by(content_key.c.day)
            )
        ).all()

    purged_objects = purged_days = 0
    for kind, principal_id, day, purged_at in unpurged:
        prefix = day_prefix(kind, principal_id, day)
        async with sessionmaker() as session, session.begin():
            if await protected(session, kind, principal_id, day):
                held += 1
                continue
            try:
                count = await objects.delete_prefix(prefix)
            except Exception:
                logger.exception("failed to purge %s; will retry next run", prefix)
                await audit.append(
                    session,
                    SYSTEM_ACTOR,
                    "content_key.purge_failed",
                    "content_key",
                    prefix.rstrip("/"),
                    after={"retry": True},
                )
                failures += 1
                continue
            if purged_at is not None and count == 0:
                continue
            await session.execute(
                content_key.update()
                .where(
                    (content_key.c.principal_kind == kind)
                    & (content_key.c.principal_id == principal_id)
                    & (content_key.c.day == day)
                )
                .values(purged_at=datetime.now(UTC))
            )
            await audit.append(
                session,
                SYSTEM_ACTOR,
                "content_key.purge",
                "content_key",
                prefix.rstrip("/"),
                after={"objects_deleted": count},
                note=note,
            )
        purged_objects += count
        purged_days += 1
    return ShredReport(destroyed, purged_objects, purged_days, failures, held)


class OrgSample(BaseModel, extra="forbid"):
    percent: int = Field(ge=1, le=100, strict=True)
    days: int = Field(ge=1, le=90, strict=True)
    authorization: str = Field(min_length=1, max_length=120, pattern=r"\S")


async def _customer(session: AsyncSession, target: str, lock: bool = False) -> CustomerOrg:
    org = await session.get(
        CustomerOrg, uuid.UUID(target), with_for_update=lock, populate_existing=lock
    )
    if org is None:
        raise ApprovalError(404, "客户组织不存在")
    return org


def _sampling_state(org: CustomerOrg) -> dict[str, Any]:
    return {
        "name": org.name,
        "percent": org.content_sample_percent,
        "sample_until": org.sample_until.isoformat() if org.sample_until else None,
    }


async def _org_snapshot(session: AsyncSession, target: str) -> dict[str, Any]:
    org = await _customer(session, target)
    if org.status != CustomerOrgStatus.ACTIVE:
        raise ApprovalError(409, "组织尚未开户或已经停用")
    return _sampling_state(org)


async def _sample_apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, OrgSample)
    org = await _customer(session, approval.target_id, True)
    before = _sampling_state(org)
    if org.status != CustomerOrgStatus.ACTIVE or before != approval.current:
        raise ApprovalError(409, "组织状态或策略已变化，请重新申请")
    org.content_sample_percent = payload.percent
    org.sample_until = (
        datetime.now(UTC) + timedelta(days=payload.days) if payload.percent < 100 else None
    )
    return before, _sampling_state(org)


async def _sample_project(session: AsyncSession, litellm: LiteLLMAdmin, target: str) -> None:
    org = await _customer(session, target, True)
    if org.status != CustomerOrgStatus.CLOSED:
        await project_customer_org(litellm, org)


ORG_SAMPLE = register(
    ApprovalKind(
        type="org_content_sample",
        target_type="customer_org",
        payload_model=OrgSample,
        submit_permission=("content_retention", "request"),
        decide_permission=("content", "approve_access"),
        snapshot=_org_snapshot,
        apply=_sample_apply,
        project=_sample_project,
        department_of=lambda _: None,
    )
)
