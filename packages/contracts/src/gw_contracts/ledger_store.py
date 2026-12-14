"""账本在 PG 中的读写（方案 5.8），门户与 portal_worker 共用。

表结构与数据库兜底的不变式见门户迁移 0008：交易与分录只增不改、提交时借贷必须平衡、
科目余额缓存只能由分录插入触发器更新。这里只用 SQL，不依赖门户的 ORM 模型。

- 入账幂等：每笔交易带业务幂等键，重复入账返回原交易 id
- 并发：消费先按 id 顺序锁住客户组织的科目行再读余额；分录按科目 id 顺序插入，
  触发器更新余额时的加锁顺序一致，不会死锁
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from gw_domain.ledger import (
    ORG_ACCOUNTS,
    Account,
    Balances,
    Transaction,
    allocate,
    consumption,
    customer_view,
)

Db = AsyncSession | AsyncConnection
AccountKey = tuple[Account, uuid.UUID | None]


@dataclass(frozen=True, slots=True)
class Posted:
    txn_id: uuid.UUID
    created: bool  # False：幂等键已存在，未重复入账


async def account_ids(db: Db, keys: set[AccountKey]) -> dict[AccountKey, int]:
    """按需建科目并返回 id。"""
    ordered = sorted(keys, key=lambda k: (k[0].value, str(k[1])))
    codes = [code.value for code, _ in ordered]
    orgs = [org for _, org in ordered]
    await db.execute(
        text(
            "INSERT INTO ledger_account (code, customer_org_id)"
            " SELECT * FROM unnest(CAST(:codes AS varchar[]), CAST(:orgs AS uuid[]))"
            " ON CONFLICT ON CONSTRAINT ledger_account_code_org DO NOTHING"
        ),
        {"codes": codes, "orgs": orgs},
    )
    rows = await db.execute(
        text(
            "SELECT id, code, customer_org_id FROM ledger_account"
            " WHERE code = ANY(CAST(:codes AS varchar[]))"
            " AND (customer_org_id IS NULL OR customer_org_id = ANY(CAST(:orgs AS uuid[])))"
        ),
        {"codes": codes, "orgs": [o for o in orgs if o is not None]},
    )
    found = {(Account(code), org): id_ for id_, code, org in rows}
    return {key: found[key] for key in keys}


async def post(
    db: Db,
    txn: Transaction,
    *,
    kind: str,
    idempotency_key: str,
    actor: str,
    customer_org_id: uuid.UUID | None,
    approval_id: uuid.UUID | None = None,
    memo: str = "",
) -> Posted:
    """写入一笔交易；幂等键已存在时返回原交易，不重复入账。"""
    txn_id = await db.scalar(
        text(
            "INSERT INTO ledger_txn"
            " (id, kind, idempotency_key, customer_org_id, approval_id, actor, memo)"
            " VALUES (:id, CAST(:kind AS ledger_txn_kind), :key, :org, :approval, :actor, :memo)"
            " ON CONFLICT (idempotency_key) DO NOTHING RETURNING id"
        ),
        {
            "id": uuid.uuid4(),
            "kind": kind,
            "key": idempotency_key,
            "org": customer_org_id,
            "approval": approval_id,
            "actor": actor,
            "memo": memo,
        },
    )
    if txn_id is None:
        existing = await db.scalar(
            text("SELECT id FROM ledger_txn WHERE idempotency_key = :key"),
            {"key": idempotency_key},
        )
        assert existing is not None
        return Posted(existing, False)
    ids = await account_ids(db, {(p.account, p.customer_org_id) for p in txn.postings})
    entries = sorted((ids[(p.account, p.customer_org_id)], p.amount_micros) for p in txn.postings)
    await db.execute(
        text(
            "INSERT INTO ledger_entry (txn_id, account_id, amount_micros)"
            " SELECT :txn, * FROM unnest(CAST(:accounts AS bigint[]), CAST(:amounts AS bigint[]))"
        ),
        {"txn": txn_id, "accounts": [a for a, _ in entries], "amounts": [m for _, m in entries]},
    )
    return Posted(txn_id, True)


async def balances(db: Db, org_id: uuid.UUID, *, lock: bool = False) -> Balances:
    """客户视角的余额。lock=True 时锁住该组织的科目行，直到事务结束。"""
    if lock:
        await account_ids(db, {(a, org_id) for a in ORG_ACCOUNTS})
    rows = await db.execute(
        text(
            "SELECT code, balance_micros FROM ledger_account WHERE customer_org_id = :org"
            " ORDER BY id" + (" FOR UPDATE" if lock else "")
        ),
        {"org": org_id},
    )
    raw = {Account(code): int(amount) for code, amount in rows}
    return Balances(
        paid_micros=customer_view(Account.ORG_PAID, raw.get(Account.ORG_PAID, 0)),
        gifted_micros=customer_view(Account.ORG_GIFTED, raw.get(Account.ORG_GIFTED, 0)),
        receivable_micros=customer_view(Account.ORG_RECEIVABLE, raw.get(Account.ORG_RECEIVABLE, 0)),
        refunding_micros=customer_view(Account.ORG_REFUNDING, raw.get(Account.ORG_REFUNDING, 0)),
    )


async def consume(
    db: Db,
    org_id: uuid.UUID,
    credit_limit_micros: int,
    amount_micros: int,
    *,
    idempotency_key: str,
    actor: str,
    memo: str = "",
    kind: str = "consumption",
) -> Posted:
    """按「赠送 → 实付 → 授信」顺序扣减一笔消费（或购买套餐）并记营业收入。"""
    existing = await db.scalar(
        text("SELECT id FROM ledger_txn WHERE idempotency_key = :key"), {"key": idempotency_key}
    )
    if existing is not None:
        return Posted(existing, False)
    current = await balances(db, org_id, lock=True)
    split = allocate(amount_micros, current, credit_limit_micros)
    return await post(
        db,
        consumption(org_id, split),
        kind=kind,
        idempotency_key=idempotency_key,
        actor=actor,
        customer_org_id=org_id,
        memo=memo,
    )
