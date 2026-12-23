"""最新一次审批决定基线和限时版本，历史版本保留供在途请求结算。"""

import uuid
from datetime import datetime

from sqlalchemy import text

from gw_contracts.ledger_store import Db


async def effective_version(
    db: Db, org: uuid.UUID | None = None, at: datetime | None = None
) -> int | None:
    result = await db.scalar(
        text("""
            SELECT CASE WHEN r.version IS NULL OR (
              (cardinality(r.orgs)=0 OR CAST(:org AS uuid)=ANY(r.orgs))
              AND r.starts <= coalesce(CAST(:at AS timestamptz),now())
              AND (r.ends IS NULL OR r.ends>coalesce(CAST(:at AS timestamptz),now()))
            ) THEN b.version ELSE r.base END
            FROM price_book b LEFT JOIN price_release r ON b.version=r.version
            WHERE b.published_at <= coalesce(CAST(:at AS timestamptz),'infinity'::timestamptz)
            ORDER BY b.version DESC LIMIT 1
        """),
        {"org": org, "at": at},
    )
    return int(result) if result is not None else None
