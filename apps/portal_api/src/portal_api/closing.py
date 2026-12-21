"""日对账和出账挂起共用同一套差异标准。"""

import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.plans import BILLING_TZ
from portal_api import audit

# 以结算幂等键关联。反向检查孤立分录，不能只查已有调用的外键。
BASE = """
WITH scoped AS (
  SELECT u.settle_key AS reference, u.customer_org_id AS org, u.model, u.call_id,
         u.bill_micros AS billed,u.channel_id AS channel,
         p.amount AS supplier_cost,p.supplier_line,coalesce(p.revision,0) AS revision,
         u.cost_micros AS cost,u.price_version AS version,u.unpriced,u.ledger_txn_id AS linked,
         t.id AS txn,t.customer_org_id AS posted_org, t.kind,
         CASE WHEN u.plan_bucket_id IS NOT NULL THEN '套餐'
         WHEN u.point_quote->>'wallet'='true' THEN '点数' ELSE '正常' END AS mode
  FROM usage_record u LEFT JOIN ledger_txn t ON t.idempotency_key=u.settle_key
  LEFT JOIN LATERAL (
    SELECT amount,supplier_line,revision FROM supplier_charge WHERE reference=u.settle_key
    ORDER BY revision DESC LIMIT 1
  ) p ON true
  WHERE u.created_at>=:start AND u.created_at<:stop
  UNION ALL
  SELECT t.idempotency_key,t.customer_org_id,'','',0,'',NULL,NULL,0,NULL,NULL,false,NULL,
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
      WHEN supplier_cost IS NOT NULL AND cost IS NULL THEN '缺采购价'
      WHEN supplier_cost>cost THEN '上游多计'
      WHEN supplier_cost<cost THEN '上游少计'
      ELSE mode END AS result
  FROM scoped s LEFT JOIN customer_org o ON s.org=o.id
  LEFT JOIN LATERAL (SELECT sum(amount_micros) FILTER(WHERE amount_micros>0) AS posted,
    sum(amount_micros) AS balance FROM ledger_entry WHERE txn_id=s.txn) a ON true
), lines AS (
  SELECT *,abs(posted-billed)+coalesce(abs(supplier_cost-cost),0) AS absolute_diff,
    result NOT IN ('正常','套餐','点数') AS mismatch FROM checked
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


def case_id(org: uuid.UUID, reference: str) -> uuid.UUID:
    return uuid.uuid5(org, "daily-dispute:" + reference)


async def _open_cases(session: AsyncSession, params: dict[str, date]) -> None:
    # 不在不同组织之间转发原始调用号。孤立分录的工单仅关联本组织。
    for row in (
        await session.execute(
            text(
                BASE
                + """
        SELECT org,reference,call_id,result FROM lines WHERE mismatch AND org IS NOT NULL
        ORDER BY org,reference
    """
            ),
            params,
        )
    ).mappings():
        uid = case_id(row.org, row.reference)
        made = await session.scalar(
            text("""
            INSERT INTO support_ticket(id,org,subject,severity,status,call_id,due_at)
            VALUES(:id,:org,:title,'high','open',NULLIF(:call,''),now()+interval '4 hours')
            ON CONFLICT(id) DO NOTHING RETURNING id
        """),
            {
                "id": uid,
                "org": row.org,
                "title": f"日对账差异 · {params['day']} · {row.result}",
                "call": row.call_id,
            },
        )
        if made:
            await session.execute(
                text("""
                INSERT INTO support_message(ticket,action,from_staff,note)
                VALUES(:id,'open',true,'已暂停出账。请核对计量、采购和账本，修正后重新对账。')
            """),
                {"id": uid},
            )
            await audit.append(
                session,
                audit.Actor("daily-closing", "system"),
                "ticket.reconciliation",
                "support_ticket",
                str(uid),
                after={"day": str(params["day"]), "reason": row.result},
            )


async def recheck(
    session: AsyncSession, today: date, *, only_day: date | None = None
) -> tuple[int, int]:
    """只结已结束账日。幂等重查最近三天及未解决日，事务出错保留旧挂起。"""
    await session.execute(text("SELECT pg_advisory_xact_lock(7930,1)"))
    if only_day is not None:
        if only_day >= today:
            raise ValueError("仅能复核已结束账日")
        days = {only_day}
    else:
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
            SELECT :day, h.org_id, count(*), sum(absolute_diff) FROM lines
              CROSS JOIN LATERAL (SELECT org AS org_id UNION SELECT posted_org) h
            WHERE mismatch AND h.org_id IS NOT NULL GROUP BY h.org_id
          )
          SELECT count(*),coalesce(sum(absolute_diff),0) FROM lines WHERE mismatch
        """
                ),
                params,
            )
        ).one()
        if total[0]:
            await _open_cases(session, params)
        count += int(total[0])
        delta += int(total[1])
    return count, delta
