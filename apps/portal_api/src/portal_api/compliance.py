"""合规确认单（方案 13.2、第 10 章 P2 出口）：对外运营前必须完成的前置项，逐项由合规签字。

全部签字、且留存期限的签字值与部署配置一致，合规才能打开「客户组织开户」开关。撤销任何一项会在
同一事务里关闭开关（已开户的组织不受影响，只是不能再开新户）。签字与撤销都入审计。

确认项写死在代码里：增删确认项是合规口径的变化，应经评审改代码，而不是在后台随手加减。
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import audit
from portal_api.models import ComplianceSignoff, PlatformFlag


@dataclass(frozen=True)
class Item:
    key: str
    title: str
    # reference 字段该填什么，给签字人看
    reference_hint: str
    # 是否带数值（留存期限，月）
    numeric: bool = False


ONBOARDING_FLAG = "customer_onboarding"
RETENTION_ITEM = "content_retention_period"

ITEMS: tuple[Item, ...] = (
    Item("icp_license", "增值电信业务经营许可证（ICP）", "许可证编号"),
    Item("public_security_filing", "公安机关互联网站安全备案", "备案号"),
    Item("genai_service_filing", "生成式人工智能服务备案（含深度合成算法备案）", "备案编号"),
    Item("user_agreement", "用户协议与隐私政策（个人信息处理规则）已发布", "协议版本号"),
    Item("content_moderation", "内容安全方案确认（审核接口与关键词表）", "确认单或合同编号"),
    Item(
        "real_name_verification", "实名核验方案确认（核验服务或人工审核流程）", "确认单或合同编号"
    ),
    Item(RETENTION_ITEM, "调用内容留存期限法务确认", "法务意见编号", numeric=True),
)
ITEM_KEYS = {item.key: item for item in ITEMS}


@dataclass(frozen=True)
class Readiness:
    ready: bool
    missing: tuple[str, ...]
    retention_mismatch: bool


def get_item(key: str) -> Item:
    try:
        return ITEM_KEYS[key]
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown checklist item") from exc


def signoff_state(row: ComplianceSignoff | None) -> dict[str, object] | None:
    if row is None:
        return None
    return {
        "reference": row.reference,
        "value": row.value,
        "signed_by": row.signed_by,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
    }


async def signoffs(session: AsyncSession) -> dict[str, ComplianceSignoff]:
    rows = (await session.scalars(select(ComplianceSignoff))).all()
    return {row.item: row for row in rows if row.item in ITEM_KEYS}


def readiness(rows: dict[str, ComplianceSignoff], retention_months: int) -> Readiness:
    now = datetime.now(UTC)
    missing = tuple(
        item.key
        for item in ITEMS
        if item.key not in rows or ((end := rows[item.key].expires_at) is not None and end <= now)
    )
    retention = rows.get(RETENTION_ITEM)
    mismatch = retention is not None and retention.value != retention_months
    return Readiness(
        ready=not missing and not mismatch, missing=missing, retention_mismatch=mismatch
    )


async def ensure_ready(session: AsyncSession, retention_months: int) -> None:
    """开户开关打开前调用：未签齐或留存期限与配置不符时 409。"""
    state = readiness(await signoffs(session), retention_months)
    if state.ready:
        return
    detail: list[str] = []
    if state.missing:
        detail.append("checklist incomplete: " + ", ".join(state.missing))
    if state.retention_mismatch:
        detail.append(f"signed retention period differs from configured {retention_months} months")
    raise HTTPException(status.HTTP_409_CONFLICT, "; ".join(detail))


async def lock_onboarding(session: AsyncSession, *, shared: bool = False) -> None:
    """签字、开关和开户共享同一事务锁。首次配置空表时也能串行化，开户可并行。"""
    sql = (
        "SELECT pg_advisory_xact_lock_shared(7140, 1)"
        if shared
        else "SELECT pg_advisory_xact_lock(7140, 1)"
    )
    await session.execute(text(sql))


async def sign(
    session: AsyncSession,
    actor: audit.Actor,
    key: str,
    reference: str,
    value: int | None,
    note: str,
    retention_months: int,
    expires_at: datetime | None = None,
) -> ComplianceSignoff:
    await lock_onboarding(session)
    if expires_at is not None and (expires_at.tzinfo is None or expires_at <= datetime.now(UTC)):
        raise HTTPException(422, "签核到期时间应晚于当前时间")
    reference = reference.strip()
    if not reference:
        raise HTTPException(422, "请填写凭据")
    item = get_item(key)
    if item.numeric and value is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "value is required")
    if not item.numeric and value is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "item takes no value")
    if key == RETENTION_ITEM and value != retention_months:
        # 签的期限必须就是系统实际执行的期限，否则签字没有意义
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"deployment retains content for {retention_months} months; "
            "change the deployment first or sign that period",
        )
    row = await session.get(ComplianceSignoff, key, with_for_update=True)
    before = signoff_state(row)
    if row is None:
        row = ComplianceSignoff(item=key, reference=reference, signed_by=actor.subject)
        session.add(row)
    row.reference = reference
    row.expires_at = expires_at
    row.value = value
    row.note = note
    row.signed_by = actor.subject
    row.signed_at = datetime.now(UTC)
    await session.flush()
    await audit.append(
        session,
        actor,
        "compliance.sign",
        "compliance_signoff",
        key,
        before=before,
        after=signoff_state(row),
        note=note,
    )
    return row


async def revoke(session: AsyncSession, actor: audit.Actor, key: str, note: str) -> bool:
    """撤销签字，并关闭开户开关。返回开关是否因此被关闭。"""
    await lock_onboarding(session)
    get_item(key)
    row = await session.get(ComplianceSignoff, key, with_for_update=True)
    if row is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "item is not signed")
    before = signoff_state(row)
    await session.delete(row)
    await audit.append(
        session,
        actor,
        "compliance.revoke",
        "compliance_signoff",
        key,
        before=before,
        after=None,
        note=note,
    )
    return await close_onboarding(session, actor, f"checklist item {key} revoked")


async def close_onboarding(session: AsyncSession, actor: audit.Actor, note: str) -> bool:
    flag = await session.get(PlatformFlag, ONBOARDING_FLAG, with_for_update=True)
    if flag is None or not flag.enabled:
        return False
    flag.enabled = False
    flag.updated_by = actor.subject
    await audit.append(
        session,
        actor,
        "platform_flag.set",
        "platform_flag",
        ONBOARDING_FLAG,
        before={"enabled": True},
        after={"enabled": False},
        note=note,
    )
    return True
