"""使用余额同步的账本快照加载已开通组织，记录网关观察到的预扣。"""

import json
import uuid
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from gw_contracts.billing_state import BillingState


async def point_projection(conn: AsyncConnection, now: datetime) -> dict[str, dict[str, Any]]:
    configs = {
        str(row.org): {
            "revision": row.revision,
            "enabled": row.enabled,
            "fallback": row.fallback,
            "concurrency": row.concurrency,
            "rpm": row.rpm,
            "addon_first": row.addon_first,
            "frozen": row.frozen,
            "lots": [],
        }
        for row in await conn.execute(
            text("""
        SELECT p.*,EXISTS(SELECT 1 FROM point_check c WHERE c.org=p.org
        AND c.mismatches>0) frozen FROM point_policy p
    """)
        )
    }
    if not configs:
        return {}
    rows = await conn.execute(
        text("""
        SELECT b.*,o.fallback,o.concurrency,o.rpm,o.addon_first,
            (SELECT sum(units) FROM point_entry e WHERE e.org=b.org AND e.batch=b.id) available
        FROM point_batch b JOIN point_policy p ON p.org=b.org AND p.enabled
        LEFT JOIN point_offer_order a ON a.org=b.org AND a.key=b.id
        LEFT JOIN point_offer o ON o.id=a.offer
        WHERE (b.expires IS NULL OR b.expires>:now)
          AND NOT EXISTS(SELECT 1 FROM point_txn t WHERE t.org=b.org
              AND t.kind IN ('cancel','upgrade') AND t.body->>'batch'=b.id)
        ORDER BY coalesce(b.expires,b.starts),b.starts,b.id
    """),
        {"now": now},
    )
    for b in rows:
        if b.available <= 0 and not b.fallback:
            continue
        item: dict[str, Any] = {
            "id": b.id,
            "start": int(b.starts.timestamp() * 1000),
            "exp": int(b.expires.timestamp() * 1000) if b.expires else 9 * 10**15,
            "source": b.source,
            "unit": b.unit,
            "available": int(b.available),
            "models": list(b.models),
        }
        if b.fallback:
            item["policy"] = {
                "fallback": b.fallback,
                "concurrency": b.concurrency,
                "rpm": b.rpm,
                "addon_first": b.addon_first,
            }
        configs[str(b.org)]["lots"].append(item)
    return configs


async def record_holds(
    engine: AsyncEngine, state: BillingState, org: str, revision: int, at: datetime
) -> None:
    totals: Counter[str] = Counter()
    count = 0
    for key in await state.open_holds(org):
        hold = await state.hold(key)
        if hold and hold.point_holds is not None:
            totals.update(hold.point_holds)
            count += 1
    async with engine.begin() as conn:
        await conn.execute(
            text("""
            UPDATE point_policy SET held=:held,reserved=cast(:lots AS jsonb),
            observed_at=:at,synced=:revision WHERE org=:org AND revision=:revision
                AND (observed_at IS NULL OR observed_at<=:at)
        """),
            {
                "org": uuid.UUID(org),
                "revision": revision,
                "at": at,
                "lots": json.dumps(totals),
                "held": count,
            },
        )
