"""本地试运行的对账与到期提醒。仅写站内信，无外部通知或支付。"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts import point_store
from gw_domain.plans import BILLING_TZ
from portal_api import point_refill


async def run(engine: AsyncEngine, now: datetime, *, trial: bool = True) -> int:
    async with engine.connect() as db:
        orgs = list(
            await db.scalars(
                text("SELECT org FROM point_txn UNION SELECT org FROM point_refill WHERE enabled")
            )
        )
    differences = 0
    for org in orgs:
        async with engine.begin() as db:
            report = await point_store.reconcile(db, org, now, save=True)
            if report.discrepancies:
                differences += len(report.discrepancies)
                continue
            await point_store.expire(db, org, now)
            if trial:
                await point_refill.evaluate(db, org, now)
            for b in await point_store.batches(db, org):
                if (
                    b.source == "plan"
                    and b.remaining
                    and b.expires
                    and b.active(now)
                    and b.expires <= now + timedelta(days=7)
                ):
                    await db.execute(
                        text("""
                        INSERT INTO customer_notification(id,customer_org_id,kind,title,body)
                        VALUES (:id,:org,'point_plan_expiring','套餐即将到期',:body)
                        ON CONFLICT(id) DO NOTHING
                    """),
                        {
                            "id": uuid.uuid5(uuid.NAMESPACE_URL, f"point-renew:{org}:{b.id}"),
                            "org": org,
                            "body": f"批次 {b.id[-8:]} 将于 "
                            f"{b.expires.astimezone(BILLING_TZ):%Y-%m-%d %H:%M} 到期，"
                            "可在充值与账单中查看后续安排。剩余额度不滚存。",
                        },
                    )
                if (
                    b.source == "gift"
                    and b.remaining
                    and b.expires
                    and now < b.expires <= now + timedelta(days=7)
                ):
                    await db.execute(
                        text("""
                        INSERT INTO customer_notification(id,customer_org_id,kind,title,body)
                        VALUES (:id,:org,'points_expiring','赠点即将到期',:body)
                        ON CONFLICT(id) DO NOTHING
                    """),
                        {
                            "id": uuid.uuid5(uuid.NAMESPACE_URL, f"point-expiry:{org}:{b.id}"),
                            "org": org,
                            "body": f"{b.remaining // 100}.{b.remaining % 100:02d} 赠送点点"
                            f"将于 {b.expires.astimezone(BILLING_TZ):%Y-%m-%d %H:%M} 到期，"
                            "请及时查看可用批次。",
                        },
                    )
    return differences
