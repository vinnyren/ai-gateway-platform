"""兑换码（方案 5.8）：批次经审批创建 → 首次也是唯一一次导出时生成码（只存哈希）→ 客户兑换。

- 资金性质：paid（售卖给渠道商，兑换进实付余额，对方科目「兑换码待清算」）；
  gifted（活动，兑换进赠送余额，对方科目营销费用）
- 码 128 bit CSPRNG；导出只能一次、入审计（只记数量，不记码）；之后谁也看不到明文
- 兑换在持有码行锁的事务里：校验未用、批次已导出且未过期 → 记账（幂等键 redeem:<码 id>）→ 标记已用
"""

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.ledger import Account, gift, top_up
from gw_domain.payments import new_redeem_code, redeem_code_hash
from portal_api import audit, ledger
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.customer import load_org
from portal_api.models import (
    Approval,
    CustomerOrgStatus,
    LedgerTxnKind,
    RedeemBatch,
    RedeemCode,
)


class RedeemBatchCreate(BaseModel):
    fund_nature: Literal["paid", "gifted"]
    face_value_micros: int = Field(gt=0, le=100_000 * 1_000_000)
    quantity: int = Field(ge=1, le=10_000)
    expires_at: datetime
    memo: str = Field(min_length=1, max_length=500)

    @field_validator("expires_at")
    @classmethod
    def _future(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value <= datetime.now(UTC):
            raise ValueError("expires_at must be a timezone-aware time in the future")
        return value


def batch_state(batch: RedeemBatch) -> dict[str, Any]:
    return {
        "fund_nature": batch.fund_nature,
        "face_value_micros": batch.face_value_micros,
        "quantity": batch.quantity,
        "expires_at": batch.expires_at.isoformat(),
        "exported": batch.exported_at is not None,
    }


async def _snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    try:
        batch_id = uuid.UUID(target_id)
    except ValueError as exc:
        raise ApprovalError(422, "batch id must be a UUID") from exc
    if await session.get(RedeemBatch, batch_id) is not None:
        raise ApprovalError(409, "redeem batch already exists")
    return {"exists": False}


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, RedeemBatchCreate)
    batch = RedeemBatch(
        id=uuid.UUID(approval.target_id),
        fund_nature=payload.fund_nature,
        face_value_micros=payload.face_value_micros,
        quantity=payload.quantity,
        expires_at=payload.expires_at,
        memo=payload.memo,
        approval_id=approval.id,
    )
    session.add(batch)
    await session.flush()
    return {"exists": False}, batch_state(batch)


async def _project(session: AsyncSession, litellm: LiteLLMAdmin, target_id: str) -> None:
    """兑换码不涉及网关。"""


REDEEM_BATCH_CREATE = register(
    ApprovalKind(
        type="redeem_batch_create",
        target_type="redeem_batch",
        payload_model=RedeemBatchCreate,
        submit_permission=("redeem", "request"),
        decide_permission=("redeem", "approve"),
        snapshot=_snapshot,
        apply=_apply,
        project=_project,
        department_of=lambda _target: None,
    )
)


async def export_codes(
    session: AsyncSession, actor: audit.Actor, batch_id: uuid.UUID
) -> tuple[RedeemBatch, list[str]]:
    """生成并返回整批明文码。只能调用一次（批次行锁＋exported_at 保证）。调用方提交。"""
    batch = await session.get(RedeemBatch, batch_id, with_for_update=True, populate_existing=True)
    if batch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "redeem batch not found")
    if batch.exported_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "redeem batch was already exported")
    codes = [new_redeem_code() for _ in range(batch.quantity)]
    session.add_all(
        RedeemCode(id=uuid.uuid4(), batch_id=batch.id, code_hash=redeem_code_hash(c)) for c in codes
    )
    batch.exported_at = datetime.now(UTC)
    batch.exported_by = actor.subject
    await session.flush()
    await audit.append(
        session,
        actor,
        "redeem.export",
        "redeem_batch",
        str(batch.id),
        after=batch_state(batch),
        note=f"{len(codes)} codes exported once",
    )
    return batch, codes


async def redeem(
    session: AsyncSession, actor: audit.Actor, org_id: uuid.UUID, code: str
) -> tuple[RedeemCode, RedeemBatch]:
    org = await load_org(session, org_id, share=True)
    if org.status == CustomerOrgStatus.CLOSED:
        raise HTTPException(status.HTTP_409_CONFLICT, "customer org is closed")
    found = await session.scalar(
        select(RedeemCode).where(RedeemCode.code_hash == redeem_code_hash(code)).with_for_update()
    )
    # 码不存在与已被使用给同样的回答，不帮人枚举
    if found is None or found.used_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invalid or used redeem code")
    batch = await session.get(RedeemBatch, found.batch_id)
    assert batch is not None
    now = datetime.now(UTC)
    if batch.expires_at <= now:
        raise HTTPException(status.HTTP_409_CONFLICT, "redeem code has expired")
    if batch.fund_nature == "paid":
        txn, kind = (
            top_up(org_id, batch.face_value_micros, Account.CLEARING_REDEEM_CODE),
            LedgerTxnKind.TOP_UP,
        )
    else:
        txn, kind = gift(org_id, batch.face_value_micros), LedgerTxnKind.GIFT
    posted = await ledger.post(
        session,
        txn,
        kind=kind,
        idempotency_key=f"redeem:{found.id}",
        actor=actor.subject,
        customer_org_id=org_id,
        memo=f"redeem batch {batch.id}",
    )
    found.used_by_org = org_id
    found.used_at = now
    found.ledger_txn_id = posted.txn_id
    await session.flush()
    await audit.append(
        session,
        actor,
        "redeem.use",
        "redeem_code",
        str(found.id),
        after={
            "customer_org_id": str(org_id),
            "batch_id": str(batch.id),
            "fund_nature": batch.fund_nature,
            "face_value_micros": batch.face_value_micros,
        },
    )
    return found, batch
