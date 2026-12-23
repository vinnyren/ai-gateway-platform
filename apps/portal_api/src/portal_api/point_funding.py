"""点点订阅以组织实付余额结算，退款只冲销原实付收入。"""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

from gw_contracts import ledger_store
from gw_domain.ledger import Account, Posting, Transaction


async def settle(session: ledger_store.Db, org: UUID, key: str, actor: str) -> UUID | None:
    # 与点账共用事务和组织锁，按已核实的升级抵扣或退订金额记账。
    amount = (
        await session.execute(
            text("SELECT micros FROM point_funds WHERE org=:org AND key=:key"),
            {"org": org, "key": key},
        )
    ).scalar_one()
    if amount == 0:
        return None
    balance = await ledger_store.balances(session, org, lock=True)
    if amount > 0 and balance.paid_micros < amount:
        raise HTTPException(402, "组织实付余额不足，未扣款或发放额度")
    posted = await ledger_store.post(
        session,
        Transaction((Posting(Account.ORG_PAID, amount, org), Posting(Account.REVENUE, -amount))),
        kind="plan_purchase",
        actor=actor,
        customer_org_id=org,
        idempotency_key=f"point-offer:{org}:{key}",
        memo=f"点点{'扣款' if amount > 0 else '退订'} {key}",
    )
    if not posted.created:
        raise HTTPException(409, "该订单已有资金流水，请核对账本")
    await session.execute(
        text("INSERT INTO point_payment(org,key,ledger_txn_id) VALUES(:org,:key,:txn)"),
        {"org": org, "key": key, "txn": posted.txn_id},
    )
    return posted.txn_id
