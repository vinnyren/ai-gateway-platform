"""以入账日逐笔对照客户计量与复式账。套餐、试点点数和零价不会生成现金分录。"""

import csv
import io
from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import text

from gw_domain.plans import BILLING_TZ
from portal_api import audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require

router = APIRouter()


class ClosingRow(BaseModel):
    reference: str
    customer: str
    model: str
    billed: int
    posted: int
    cost: int | None
    result: str
    version: int | None
    call_id: str


class ClosingSummary(BaseModel):
    day: date
    checked: int
    billed: int
    posted: int
    known_cost: int
    missing_cost: int
    exceptions: int
    absolute_delta: int
    rows: list[ClosingRow]


# 以结算幂等键关联。反向检查孤立分录，不能只查已有调用的外键。
_BASE = """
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


def _bounds(day: date) -> dict[str, datetime]:
    today = datetime.now(BILLING_TZ).date()
    if not today - timedelta(days=89) <= day <= today:
        raise HTTPException(422, "请选择最近 90 天内的账日")
    start = datetime.combine(day, datetime.min.time(), BILLING_TZ)
    return {"start": start, "stop": start + timedelta(days=1)}


async def _check_permission(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    for obj in ("statement", "ledger"):
        await require(request, session, principal, None, obj, "read")


@router.get("/daily-closing")
async def daily_closing(
    day: date, request: Request, session: SessionDep, principal: PrincipalDep
) -> ClosingSummary:
    await _check_permission(request, session, principal)
    rows = (
        (
            await session.execute(
                text(
                    _BASE
                    + """
        SELECT *,count(*) OVER() AS checked,sum(billed) OVER() AS bills,
           sum(posted) OVER() AS entries,coalesce(sum(cost) OVER(),0) AS known_cost,
           count(*) FILTER(WHERE cost IS NULL AND mode<>'缺计量') OVER() AS missing_cost,
           count(*) FILTER(WHERE mismatch) OVER() AS exceptions,
           sum(abs(posted-billed)) OVER() AS absolute_delta
        FROM lines ORDER BY mismatch DESC,reference LIMIT 100"""
                ),
                _bounds(day),
            )
        )
        .mappings()
        .all()
    )
    counts = rows[0] if rows else {}
    return ClosingSummary(
        day=day,
        checked=counts.get("checked", 0),
        billed=counts.get("bills", 0),
        posted=counts.get("entries", 0),
        known_cost=counts.get("known_cost", 0),
        missing_cost=counts.get("missing_cost", 0),
        exceptions=counts.get("exceptions", 0),
        absolute_delta=counts.get("absolute_delta", 0),
        rows=[ClosingRow.model_validate(row) for row in rows],
    )


def csv_safe(value: str) -> str:
    return (
        "'" + value
        if value.lstrip().startswith(("=", "-", "+", "@")) or value.startswith(("\t", "\r", "\n"))
        else value
    )


@router.get("/daily-closing.csv")
async def daily_export(
    day: date, request: Request, session: SessionDep, principal: PrincipalDep, actor: ActorDep
) -> Response:
    await _check_permission(request, session, principal)
    rows = (
        await session.execute(
            text(
                _BASE
                + """
        SELECT reference,customer,model,billed,posted,cost,result,version,call_id
        FROM lines ORDER BY mismatch DESC,reference LIMIT 50001"""
            ),
            _bounds(day),
        )
    ).all()
    if len(rows) > 50000:
        raise HTTPException(409, "超过单日在线导出上限，请使用归档账单")
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        ["结算键", "客户", "模型", "计费微元", "入账微元", "成本微元", "状态", "价目版本", "调用号"]
    )
    for row in rows:
        writer.writerow([csv_safe(x) if isinstance(x, str) else x for x in row])
    await audit.append(
        session, actor, "closing.export", "closing", day.isoformat(), after={"rows": len(rows)}
    )
    await session.commit()
    return Response(
        "\ufeff" + output.getvalue(),
        media_type="text/csv",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="closing-{day}.csv"',
        },
    )
