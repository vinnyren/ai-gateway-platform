"""价目表发布（方案 5.6、5.10）：发起人提交完整的新版本内容，复核人批准后成为新的不可变版本。

审批单就是草稿：payload 是完整的新价目表，current 是发起时的现行版本，复核人据此对照。
同一时刻只允许一张待审的价目表发布单（审批的部分唯一索引，目标固定为 "price_book"），
所以批准时取 max(version)+1 不会与另一次发布冲突；主键唯一约束兜底。

网关侧生效由 portal_worker 完成：它把最新版本的售价快照写入 Valkey（gw_contracts.price_snapshot）。
"""

from typing import Any

from pydantic import BaseModel, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.price_book import PriceBook
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.models import Approval, CustomerOrg, PriceBookVersion

TARGET_ID = "price_book"


class PriceBookPublish(BaseModel):
    content: dict[str, Any]

    @field_validator("content")
    @classmethod
    def _valid(cls, content: dict[str, Any]) -> dict[str, Any]:
        PriceBook.parse(content)  # PriceBookError 是 ValueError，pydantic 会转成校验错误
        return content


async def lock_tiers(session: AsyncSession, *, publishing: bool) -> None:
    """允许并行改级，发布时独占，避免审批和客户改级同时通过对旧状态的检查。"""
    sql = (
        "SELECT pg_advisory_xact_lock(7140, 2)"
        if publishing
        else "SELECT pg_advisory_xact_lock_shared(7140, 2)"
    )
    await session.execute(text(sql))


async def latest(session: AsyncSession) -> PriceBookVersion | None:
    version: PriceBookVersion | None = await session.scalar(
        select(PriceBookVersion).order_by(PriceBookVersion.version.desc()).limit(1)
    )
    return version


def _state(book: PriceBookVersion | None) -> dict[str, Any]:
    if book is None:
        return {"version": None}
    return {"version": book.version, "content": book.content}


async def _snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    if target_id != TARGET_ID:
        raise ApprovalError(404, "unknown price book target")
    return _state(await latest(session))


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, PriceBookPublish) and approval.checker is not None
    await lock_tiers(session, publishing=True)
    tiers = PriceBook.parse(payload.content).tiers
    affected = (
        await session.execute(
            select(CustomerOrg.price_tier, func.count())
            .where(CustomerOrg.price_tier.not_in(tiers.keys()))
            .group_by(CustomerOrg.price_tier)
            .order_by(CustomerOrg.price_tier)
        )
    ).all()
    if affected:
        detail = "、".join(f"{tier}（{count} 家）" for tier, count in affected)
        raise ApprovalError(409, f"仍有客户使用以下价格等级，请先迁移客户或保留等级。{detail}")
    before = await latest(session)
    next_version = (
        await session.scalar(select(func.coalesce(func.max(PriceBookVersion.version), 0))) or 0
    ) + 1
    book = PriceBookVersion(
        version=next_version,
        content=payload.content,
        approval_id=approval.id,
        maker=approval.maker,
        checker=approval.checker,
    )
    session.add(book)
    await session.flush()
    # 审计只记版本号：完整内容已在审批单与价目表行里，不在审计链里重复一份
    return {"version": before.version if before else None}, {"version": next_version}


async def _project(session: AsyncSession, litellm: LiteLLMAdmin, target_id: str) -> None:
    """价目快照由 portal_worker 同步到 Valkey，这里无需调用网关。"""


PRICE_BOOK_PUBLISH = register(
    ApprovalKind(
        type="price_book_publish",
        target_type="price_book",
        payload_model=PriceBookPublish,
        submit_permission=("price_book", "request"),
        decide_permission=("price_book", "approve"),
        snapshot=_snapshot,
        apply=_apply,
        project=_project,
        department_of=lambda _target: None,
    )
)
