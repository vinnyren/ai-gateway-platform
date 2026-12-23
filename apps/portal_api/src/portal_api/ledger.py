"""账本（方案 5.8）：门户侧的入账入口、自洽对账与经审批的手工调账。

交易由 gw_domain.ledger 构造，PG 读写在 gw_contracts.ledger_store（与 portal_worker 的结算共用）。
入账带业务幂等键（approval:<id>、usage:<预扣 id> 等），重复入账返回原交易。
数据库兜底：交易只增不改、提交时借贷必须平衡、余额缓存只能由分录更新（迁移 0008）。
"""

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import ledger_store
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.ledger import (
    Account,
    Balances,
    Transaction,
    adjustment,
)
from portal_api import notifications
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.models import (
    Approval,
    CustomerOrg,
    CustomerOrgStatus,
    LedgerAccount,
    LedgerEntry,
    LedgerTxn,
    LedgerTxnKind,
)


async def post(
    session: AsyncSession,
    txn: Transaction,
    *,
    kind: LedgerTxnKind,
    idempotency_key: str,
    actor: str,
    customer_org_id: uuid.UUID | None,
    approval_id: uuid.UUID | None = None,
    memo: str = "",
) -> ledger_store.Posted:
    """写入一笔交易（见 gw_contracts.ledger_store.post）。"""
    return await ledger_store.post(
        session,
        txn,
        kind=kind.value,
        idempotency_key=idempotency_key,
        actor=actor,
        customer_org_id=customer_org_id,
        approval_id=approval_id,
        memo=memo,
    )


async def balances(session: AsyncSession, org_id: uuid.UUID, *, lock: bool = False) -> Balances:
    """客户视角的余额。lock=True 时锁住该组织的科目行，直到事务结束。"""
    return await ledger_store.balances(session, org_id, lock=lock)


async def consume(
    session: AsyncSession,
    org: CustomerOrg,
    amount_micros: int,
    *,
    idempotency_key: str,
    actor: str,
    memo: str = "",
) -> ledger_store.Posted:
    """按「赠送 → 实付 → 授信」顺序扣减一笔消费并记营业收入。"""
    return await ledger_store.consume(
        session,
        org.id,
        org.credit_limit_micros,
        amount_micros,
        idempotency_key=idempotency_key,
        actor=actor,
        memo=memo,
    )


def balances_state(current: Balances) -> dict[str, int]:
    return {
        "paid_micros": current.paid_micros,
        "gifted_micros": current.gifted_micros,
        "receivable_micros": current.receivable_micros,
        "refunding_micros": current.refunding_micros,
    }


@dataclass(slots=True)
class LedgerCheck:
    """对账结果。ok 为真即零差异。"""

    accounts: int = 0
    txns: int = 0
    # (科目 id, 余额缓存, 分录合计)
    drifted_accounts: list[tuple[int, int, int]] = field(default_factory=list)
    unbalanced_txns: list[uuid.UUID] = field(default_factory=list)
    total_micros: int = 0  # 全部科目余额之和，必须为零

    @property
    def ok(self) -> bool:
        return not self.drifted_accounts and not self.unbalanced_txns and self.total_micros == 0


async def reconcile(session: AsyncSession) -> LedgerCheck:
    """账本自洽检查：余额缓存 = 分录合计、每笔交易平衡、全账本合计为零。"""
    check = LedgerCheck()
    entry_sum = (
        select(LedgerEntry.account_id, func.sum(LedgerEntry.amount_micros).label("total"))
        .group_by(LedgerEntry.account_id)
        .subquery()
    )
    rows = await session.execute(
        select(
            LedgerAccount.id,
            LedgerAccount.balance_micros,
            func.coalesce(entry_sum.c.total, 0),
        ).outerjoin(entry_sum, entry_sum.c.account_id == LedgerAccount.id)
    )
    for account_id, cached, actual in rows:
        check.accounts += 1
        check.total_micros += cached
        if cached != actual:
            check.drifted_accounts.append((account_id, cached, int(actual)))
    check.txns = await session.scalar(select(func.count()).select_from(LedgerTxn)) or 0
    counts = (
        select(
            LedgerEntry.txn_id,
            func.count().label("n"),
            func.sum(LedgerEntry.amount_micros).label("total"),
        )
        .group_by(LedgerEntry.txn_id)
        .subquery()
    )
    check.unbalanced_txns = list(
        (
            await session.scalars(
                select(LedgerTxn.id)
                .outerjoin(counts, counts.c.txn_id == LedgerTxn.id)
                .where((func.coalesce(counts.c.n, 0) < 2) | (func.coalesce(counts.c.total, 0) != 0))
            )
        ).all()
    )
    return check


# ---- 手工调账（方案 5.10：maker-checker）----


class LedgerAdjust(BaseModel):
    """把客户组织的实付或赠送余额增减 delta_micros（客户视角，正数为增加）。"""

    statement_id: uuid.UUID | None = None
    statement_revision: int | None = None
    account: Literal["paid", "gifted"]
    delta_micros: int
    memo: str = Field(min_length=1, max_length=500)

    @field_validator("delta_micros")
    @classmethod
    def _nonzero(cls, delta: int) -> int:
        if delta == 0:
            raise ValueError("delta_micros must not be zero")
        return delta


_ADJUSTABLE = {"paid": Account.ORG_PAID, "gifted": Account.ORG_GIFTED}


async def _org(session: AsyncSession, target_id: str) -> CustomerOrg:
    try:
        org_id = uuid.UUID(target_id)
    except ValueError as exc:
        raise ApprovalError(404, "customer org not found") from exc
    org = await session.get(CustomerOrg, org_id)
    if org is None:
        raise ApprovalError(404, "customer org not found")
    return org


async def _snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    org = await _org(session, target_id)
    return balances_state(await balances(session, org.id))


async def check_statement(session: AsyncSession, org: uuid.UUID, payload: LedgerAdjust) -> int:
    if not payload.statement_id:
        if payload.statement_revision is not None:
            raise ApprovalError(422, "请指定要修订的账单")
        return 0
    key = {"id": payload.statement_id, "org": org}
    bill = await session.scalar(
        text("SELECT id FROM monthly_statement WHERE id=:id AND customer_org_id=:org FOR UPDATE"),
        key,
    )
    if not bill:
        raise ApprovalError(404, "未找到该组织的月结账单")
    current = int(
        await session.scalar(
            text("SELECT coalesce(max(revision),1) FROM statement_revision WHERE statement_id=:id"),
            key,
        )
        or 1
    )
    if payload.statement_revision != current:
        raise ApprovalError(409, "账单版本已变化，请重新核对差异")
    return current


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, LedgerAdjust) and approval.checker is not None
    org = await _org(session, approval.target_id)
    if org.status is CustomerOrgStatus.CLOSED:
        raise ApprovalError(409, "customer org is closed")
    version = await check_statement(session, org.id, payload)
    before = await balances(session, org.id, lock=True)
    posted = await post(
        session,
        adjustment(org.id, _ADJUSTABLE[payload.account], payload.delta_micros),
        kind=LedgerTxnKind.ADJUSTMENT,
        idempotency_key=f"approval:{approval.id}",
        actor=approval.checker,
        customer_org_id=org.id,
        approval_id=approval.id,
        memo=payload.memo,
    )
    await session.flush()
    # 调账保留原分录。只向客户公布账户、金额和可核对流水号，不带内部复核意见。
    if version:
        await session.execute(
            text("""
            INSERT INTO statement_revision(
                statement_id,revision,txn_id,approval_id,account,delta_micros,memo)
            VALUES(:bill,:rev,:txn,:approval,:account,:delta,:memo)
        """),
            {
                "bill": payload.statement_id,
                "rev": version + 1,
                "txn": posted.txn_id,
                "approval": approval.id,
                "account": payload.account,
                "delta": payload.delta_micros,
                "memo": payload.memo,
            },
        )
    delta = payload.delta_micros
    yuan, fraction = divmod(abs(delta), 1_000_000)
    await notifications.notify(
        session,
        org,
        "ledger_adjusted",
        {
            "entry": str(posted.txn_id)
            + (
                f"，关联账单 {payload.statement_id} 已更新至第 {version + 1} 版，导出可查看修订差异"
                if version
                else ""
            ),
            "account": "实付" if payload.account == "paid" else "赠送",
            "change": f"{'+' if delta >= 0 else '-'}{yuan}.{fraction:06d}",
        },
        by_email=False,
        by_sms=False,
    )
    return balances_state(before), balances_state(await balances(session, org.id))


async def _project(session: AsyncSession, litellm: LiteLLMAdmin, target_id: str) -> None:
    """余额不投影到 LiteLLM；热路径的余额由预扣模块从账本同步（P2-4）。"""


LEDGER_ADJUST = register(
    ApprovalKind(
        type="ledger_adjust",
        target_type="customer_org",
        payload_model=LedgerAdjust,
        submit_permission=("ledger", "adjust_request"),
        decide_permission=("ledger", "adjust_approve"),
        snapshot=_snapshot,
        apply=_apply,
        project=_project,
        department_of=lambda _target: None,
    )
)
