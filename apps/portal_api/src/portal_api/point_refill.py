"""经管理员授权按当日限额从组织实付余额补点，不连接支付网关。日限额不随策略修订清零。"""

import uuid
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import text

from gw_contracts import point_store
from gw_contracts.ledger_store import Db
from gw_contracts.price_release import effective_version
from gw_domain.plans import BILLING_TZ
from gw_domain.point_wallet import WalletError
from portal_api import point_funding


async def evaluate(db: Db, org: uuid.UUID, now: datetime, *, trial: bool = False) -> str:
    await point_store.lock(db, org)
    row = (
        await db.execute(
            text("SELECT * FROM point_refill WHERE org=:org AND enabled FOR UPDATE"), {"org": org}
        )
    ).first()
    if not row or (not row.funded and not trial):
        return "已关闭"
    start = now.astimezone(BILLING_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    params = {"org": org, "now": now, "start": start, "stop": start + timedelta(days=1)}
    version = await effective_version(db, org)
    available = sum(
        b.remaining
        for b in await point_store.batches(db, org)
        if b.active(now) and b.source in {"paid", "gift"}
    )
    count, used = (
        await db.execute(
            text("""
      SELECT count(*),coalesce(sum(quantity),0) FROM point_batch WHERE org=:org
        AND starts>=:start AND starts<:stop AND (id LIKE 'refill:%' OR id LIKE 'wallet-refill:%')
    """),
            params,
        )
    ).one()
    completed = False
    if row.version != version:
        reason = "价目已变化，请重新确认"
    elif not await db.scalar(
        text("SELECT 1 FROM customer_org WHERE id=:org AND status='active'"), params
    ):
        reason = "组织不可用"
    elif await db.scalar(text("SELECT 1 FROM point_check WHERE org=:org AND mismatches>0"), params):
        reason = "存在对账差异，已暂停补充"
    elif available >= row.threshold:
        reason = "余额充足"
    elif used + row.amount > row.daily or count >= 10:
        reason = "已达当日限额或次数限制"
    else:
        mode = "wallet-refill" if row.funded else "refill"
        key = f"{mode}:{start.date()}:{count + 1}"
        try:
            async with db.begin_nested():
                if not await point_store.order(
                    db,
                    org,
                    key,
                    point_store.Order(kind="paid", units=row.amount, version=row.version),
                    now,
                ):
                    raise WalletError("该笔补点已完成")
                if row.funded:
                    await point_funding.settle(db, org, key, "point-refill")
        except WalletError as exc:
            reason = str(exc)
        except HTTPException as exc:
            reason = str(exc.detail)
        else:
            completed = True
            label = "实付余额补充" if row.funded else "模拟补充"
            reason = f"{label} {row.amount // 100}.{row.amount % 100:02d} 点"
            await db.execute(
                text("""
              INSERT INTO customer_notification(id,customer_org_id,kind,title,body)
              VALUES (:id,:org,'refill','自动补点',:reason)
            """),
                {
                    "id": uuid.uuid4(),
                    "org": org,
                    "reason": reason if row.funded else reason + "，未发生真实扣款。",
                },
            )
    if not completed and reason != "余额充足":
        # Dedupe repeated worker passes without suppressing new causes or the next day.
        event = uuid.uuid5(uuid.NAMESPACE_URL, f"point-refill-alert:{org}:{start.date()}:{reason}")
        await db.execute(
            text("""
            INSERT INTO customer_notification(id,customer_org_id,kind,title,body)
            VALUES (:id,:org,'refill_failed','自动补点未执行',:reason)
            ON CONFLICT (id) DO NOTHING
        """),
            {"id": event, "org": org, "reason": reason + "，请在充值与账单核对策略和余额。"},
        )
    await db.execute(
        text("UPDATE point_refill SET checked_at=:now,outcome=:reason WHERE org=:org"),
        {**params, "reason": reason},
    )
    return reason
