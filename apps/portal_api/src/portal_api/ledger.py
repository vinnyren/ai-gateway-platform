"""账本入账与对账（方案 5.8）。交易由 gw_domain.ledger 构造，这里只负责写入 PG 与读取余额。

- 入账幂等：每笔交易带业务幂等键（如 approval:<id>、usage:<call_id>），重复入账返回原交易
- 并发：需要先读余额再决定扣减来源的入账（消费）先按 id 顺序锁住客户组织的科目行；
  分录也按科目 id 顺序插入，触发器更新余额时加锁顺序一致，不会死锁
- 数据库兜底：交易只增不改、提交时借贷必须平衡、余额缓存只能由分录更新（迁移 0008）
"""

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.ledger import (
    ORG_ACCOUNTS,
    Account,
    Balances,
    Transaction,
    adjustment,
    allocate,
    consumption,
    customer_view,
)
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

AccountKey = tuple[Account, uuid.UUID | None]


async def _account_ids(session: AsyncSession, keys: set[AccountKey]) -> dict[AccountKey, int]:
    """按需建科目并返回 id。"""
    await session.execute(
        insert(LedgerAccount)
        .values([{"code": code.value, "customer_org_id": org} for code, org in keys])
        .on_conflict_do_nothing(constraint="ledger_account_code_org")
    )
    orgs = {org for _, org in keys if org is not None}
    rows = await session.execute(
        select(LedgerAccount.id, LedgerAccount.code, LedgerAccount.customer_org_id).where(
            LedgerAccount.code.in_([code.value for code, _ in keys]),
            LedgerAccount.customer_org_id.is_(None) | LedgerAccount.customer_org_id.in_(orgs),
        )
    )
    found = {(Account(code), org): id_ for id_, code, org in rows}
    return {key: found[key] for key in keys}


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
) -> tuple[LedgerTxn, bool]:
    """写入一笔交易。返回 (交易, 是否新写入)；幂等键已存在时不重复入账。"""
    txn_id = await session.scalar(
        insert(LedgerTxn)
        .values(
            id=uuid.uuid4(),
            kind=kind,
            idempotency_key=idempotency_key,
            customer_org_id=customer_org_id,
            approval_id=approval_id,
            actor=actor,
            memo=memo,
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(LedgerTxn.id)
    )
    if txn_id is None:
        existing = await session.scalar(
            select(LedgerTxn).where(LedgerTxn.idempotency_key == idempotency_key)
        )
        assert existing is not None
        return existing, False
    ids = await _account_ids(session, {(p.account, p.customer_org_id) for p in txn.postings})
    entries = sorted(
        ((ids[(p.account, p.customer_org_id)], p.amount_micros) for p in txn.postings),
    )
    await session.execute(
        insert(LedgerEntry).values(
            [{"txn_id": txn_id, "account_id": a, "amount_micros": amount} for a, amount in entries]
        )
    )
    row = await session.get(LedgerTxn, txn_id)
    assert row is not None
    return row, True


async def balances(session: AsyncSession, org_id: uuid.UUID, *, lock: bool = False) -> Balances:
    """客户视角的余额。lock=True 时锁住该组织的科目行，直到事务结束。"""
    if lock:
        await _account_ids(session, {(a, org_id) for a in ORG_ACCOUNTS})
    query = (
        select(LedgerAccount.code, LedgerAccount.balance_micros)
        .where(LedgerAccount.customer_org_id == org_id)
        .order_by(LedgerAccount.id)
    )
    if lock:
        query = query.with_for_update()
    raw = {Account(code): amount for code, amount in await session.execute(query)}
    return Balances(
        paid_micros=customer_view(Account.ORG_PAID, raw.get(Account.ORG_PAID, 0)),
        gifted_micros=customer_view(Account.ORG_GIFTED, raw.get(Account.ORG_GIFTED, 0)),
        receivable_micros=customer_view(Account.ORG_RECEIVABLE, raw.get(Account.ORG_RECEIVABLE, 0)),
    )


async def consume(
    session: AsyncSession,
    org: CustomerOrg,
    amount_micros: int,
    *,
    idempotency_key: str,
    actor: str,
    memo: str = "",
) -> tuple[LedgerTxn, bool]:
    """按「赠送 → 实付 → 授信」顺序扣减一笔消费并记营业收入。"""
    current = await balances(session, org.id, lock=True)
    split = allocate(amount_micros, current, org.credit_limit_micros)
    return await post(
        session,
        consumption(org.id, split),
        kind=LedgerTxnKind.CONSUMPTION,
        idempotency_key=idempotency_key,
        actor=actor,
        customer_org_id=org.id,
        memo=memo,
    )


def balances_state(current: Balances) -> dict[str, int]:
    return {
        "paid_micros": current.paid_micros,
        "gifted_micros": current.gifted_micros,
        "receivable_micros": current.receivable_micros,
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


async def _apply(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, LedgerAdjust) and approval.checker is not None
    org = await _org(session, approval.target_id)
    if org.status is CustomerOrgStatus.CLOSED:
        raise ApprovalError(409, "customer org is closed")
    before = await balances(session, org.id, lock=True)
    await post(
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
