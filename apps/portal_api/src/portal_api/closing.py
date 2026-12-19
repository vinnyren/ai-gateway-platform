"""日对账和出账挂起共用同一套差异标准。"""

import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.plans import BILLING_TZ

# 以结算幂等键关联。反向检查孤立分录，不能只查已有调用的外键。
BASE = """
WITH scoped AS (
  SELECT u.settle_key AS reference, u.customer_org_id AS org, u.model, u.call_id,
         u.bill_micros AS billed,
         u.cost_micros AS cost,u.price_version AS version,u.unpriced,u.ledger_txn_id AS linked,
         t.id AS txn,t.customer_org_id AS posted_org, t.kind,
         CASE WHEN u.plan_bucket_id IS NOT NULL THEN '套餐'
         WHEN u.point_quote->>'wallet'='true' THEN '点数' ELSE '正常' END AS mode
  FROM usage_record u LEFT JOIN ledger_txn t ON t.idempotency_key=u.settle_key
  WHERE u.created_at>=:start AND u.created_at<:stop
  UNION ALL
  SELECT t.idempotency_key,t.customer_org_id,'','',0,NULL,NULL,false,NULL,
    t.id,t.customer_org_id,t.kind,'缺计量'
  FROM ledger_txn t WHERE t.kind='consumption' AND t.created_at>=:start AND t.created_at<:stop
    AND NOT EXISTS (SELECT 1 FROM usage_record u WHERE u.settle_key=t.idempotency_key)
), checked AS (
  SELECT s.*,coalesce(o.name,'未关联') AS customer, coalesce(a.posted,0) AS posted,
    CASE WHEN mode='缺计量' THEN mode WHEN unpriced THEN '缺价'
      WHEN txn IS NULL AND billed>0 THEN '缺入账'
      WHEN txn IS DISTINCT FROM linked OR (txn IS NOT NULL AND
        (org IS DISTINCT FROM posted_org OR kind<>'consumption')) THEN '关联不符'
      WHEN billed<>coalesce(a.posted,0) OR coalesce(a.balance,0)<>0 THEN '金额不符'
      ELSE mode END AS result
  FROM scoped s LEFT JOIN customer_org o ON s.org=o.id
  LEFT JOIN LATERAL (SELECT sum(amount_micros) FILTER(WHERE amount_micros>0) AS posted,
    sum(amount_micros) AS balance FROM ledger_entry WHERE txn_id=s.txn) a ON true
), lines AS (
  SELECT *,result NOT IN ('正常','套餐','点数') AS mismatch FROM checked
)
"""


async def held_customers(session: AsyncSession, day: date) -> list[str]:
    return list(
        await session.scalars(
            text("""
          SELECT name FROM closing_hold h JOIN customer_org o ON h.org=o.id
          WHERE h.day=:day ORDER BY name,o.id
    """),
            {"day": day},
        )
    )


async def blocked(session: AsyncSession, org_id: uuid.UUID, through: date) -> bool:
    # 应收滚动累计，较早的挂起也不能被后一个月绕过。
    await session.execute(text("SELECT pg_advisory_xact_lock_shared(7930,1)"))
    return bool(
        await session.scalar(
            text("""
        SELECT EXISTS(SELECT 1 FROM closing_hold WHERE org=:org AND day<=:through)
    """),
            {"org": org_id, "through": through},
        )
    )


async def recheck(session: AsyncSession, today: date) -> tuple[int, int]:
    """只结已结束账日。幂等重查最近三天及未解决日，事务出错保留旧挂起。"""
    await session.execute(text("SELECT pg_advisory_xact_lock(7930,1)"))
    days = set(await session.scalars(text("SELECT DISTINCT day FROM closing_hold")))
    days.update(today - timedelta(days=d) for d in range(1, 4))
    count = delta = 0
    for day in sorted(days):
        start = datetime.combine(day, datetime.min.time(), BILLING_TZ)
        params = {"day": day, "start": start, "stop": start + timedelta(days=1)}
        await session.execute(text("DELETE FROM closing_hold WHERE day=:day"), params)
        total = (
            await session.execute(
                text(
                    BASE
                    + """
          , held AS (
            INSERT INTO closing_hold(day,org,differences,absolute_delta)
            SELECT :day, h.org_id, count(*), sum(abs(posted-billed)) FROM lines
              CROSS JOIN LATERAL (SELECT org AS org_id UNION SELECT posted_org) h
            WHERE mismatch AND h.org_id IS NOT NULL GROUP BY h.org_id
          )
          SELECT count(*),coalesce(sum(abs(posted-billed)),0) FROM lines WHERE mismatch
        """
                ),
                params,
            )
        ).one()
        count += int(total[0])
        delta += int(total[1])
    return count, delta
