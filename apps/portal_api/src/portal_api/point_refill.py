"""只在本地试运行账本补点，不连接支付网关。日限额不随策略修订清零。"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import text

from gw_contracts import point_store
from gw_contracts.ledger_store import Db
from gw_contracts.price_release import effective_version
from gw_domain.plans import BILLING_TZ
from gw_domain.point_wallet import WalletError


async def evaluate(db: Db, org: uuid.UUID, now: datetime) -> str:
    await point_store.lock(db, org)
    row = (
        await db.execute(
            text("SELECT * FROM point_refill WHERE org=:org AND enabled FOR UPDATE"), {"org": org}
        )
    ).first()
    if not row:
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
        AND starts>=:start AND starts<:stop AND id LIKE 'refill:%'
    """),
            params,
        )
    ).one()
    if row.version != version:
        reason = "价目已变化，请重新确认"
    elif not await db.scalar(
        text("SELECT 1 FROM customer_org WHERE id=:org AND status='active'"), params
    ):
        reason = "组织不可用"
    elif available >= row.threshold:
        reason = "余额充足"
    elif used + row.amount > row.daily or count >= 10:
        reason = "已达当日限额或次数限制"
    else:
        key = f"refill:{start.date()}:{count + 1}"
        try:
            await point_store.order(
                db,
                org,
                key,
                point_store.Order(kind="paid", units=row.amount, version=row.version),
                now,
            )
        except WalletError as exc:
            reason = str(exc)
        else:
            reason = f"模拟补充 {row.amount // 100}.{row.amount % 100:02d} 点"
            await db.execute(
                text("""
              INSERT INTO customer_notification(id,customer_org_id,kind,title,body)
              VALUES (:id,:org,'refill','本地试运行自动补点',:reason)
            """),
                {"id": uuid.uuid4(), "org": org, "reason": reason + "，未发生真实扣款。"},
            )
    await db.execute(
        text("UPDATE point_refill SET checked_at=:now,outcome=:reason WHERE org=:org"),
        {**params, "reason": reason},
    )
    return reason
