"""以入账日逐笔对照客户计量与复式账。套餐、试点点数和零价不会生成现金分录。"""

import csv
import io
from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import RowMapping, select, text

from gw_domain.plans import BILLING_TZ
from portal_api import audit, closing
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
    ticket_id: str | None = None
    channel: str
    supplier_line: str | None
    supplier_cost: int | None
    revision: int


class ClosingSummary(BaseModel):
    day: date
    checked: int
    billed: int
    posted: int
    known_cost: int
    missing_cost: int
    held_customers: list[str]
    exceptions: int
    absolute_delta: int
    rows: list[ClosingRow]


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
                    closing.BASE
                    + """
        SELECT *,count(*) OVER() AS checked,sum(billed) OVER() AS bills,
           sum(posted) OVER() AS entries,coalesce(sum(cost) OVER(),0) AS known_cost,
           count(*) FILTER(WHERE cost IS NULL AND mode<>'缺计量') OVER() AS missing_cost,
           count(*) FILTER(WHERE mismatch) OVER() AS exceptions,
           sum(absolute_diff) OVER() AS absolute_delta
        FROM lines ORDER BY mismatch DESC,reference LIMIT 100"""
                ),
                _bounds(day),
            )
        )
        .mappings()
        .all()
    )
    from portal_api.models import AuditLog

    ids = {row.reference: str(closing.case_id(row.org, row.reference)) for row in rows if row.org}
    cases = set(
        await session.scalars(
            select(AuditLog.resource_id).where(
                AuditLog.action == "ticket.reconciliation",
                AuditLog.resource_id.in_(list(ids.values())),
            )
        )
    )
    counts = rows[0] if rows else {}
    return ClosingSummary(
        day=day,
        held_customers=await closing.held_customers(session, day),
        checked=counts.get("checked", 0),
        billed=counts.get("bills", 0),
        posted=counts.get("entries", 0),
        known_cost=counts.get("known_cost", 0),
        missing_cost=counts.get("missing_cost", 0),
        exceptions=counts.get("exceptions", 0),
        absolute_delta=counts.get("absolute_delta", 0),
        rows=[
            ClosingRow.model_validate(
                dict(
                    row,
                    ticket_id=ids.get(row.reference) if ids.get(row.reference) in cases else None,
                )
            )
            for row in rows
        ],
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
                closing.BASE
                + """
        SELECT reference,customer,model,billed,posted,cost,result,version,call_id,
               channel,supplier_line,supplier_cost,revision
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
        [
            "结算键",
            "客户",
            "模型",
            "计费微元",
            "入账微元",
            "成本微元",
            "状态",
            "价目版本",
            "调用号",
            "渠道",
            "上游账单行号",
            "上游微元",
            "登记版本",
        ]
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


class SupplierLine(BaseModel):
    day: date
    reference: str = Field(min_length=1, max_length=200)
    channel: str = Field(min_length=1, max_length=200)
    line: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}$")
    micros: int = Field(strict=True, ge=0, le=9_007_199_254_740_991)
    revision: int = Field(strict=True, ge=0, lt=2147483647)


@router.post("/daily-closing/supplier")
async def register_supplier_line(
    body: SupplierLine,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ClosingRow:
    """按渠道账单行号去重。更正需另一人持最新版本登记新凭证，保留原件。"""
    await _check_permission(request, session, principal)
    permission = "adjust_approve" if body.revision else "adjust_request"
    await require(request, session, principal, None, "ledger", permission)
    today = datetime.now(BILLING_TZ).date()
    bounds = _bounds(body.day)
    if body.day >= today:
        raise HTTPException(422, "当日仍在入账，请选择已结束的账日")
    await session.execute(text("SELECT pg_advisory_xact_lock(7930,1)"))
    params = {**bounds, "ref": body.reference, "channel": body.channel}
    query = text(
        closing.BASE
        + """
        SELECT * FROM lines WHERE reference=:ref AND channel=:channel AND mode<>'缺计量'
    """
    )
    original = (await session.execute(query, params)).mappings().one_or_none()
    if not original:
        raise HTTPException(404, "该渠道和账日没有对应结算记录")
    last = (
        (
            await session.execute(
                text("""
        SELECT * FROM supplier_charge WHERE reference=:ref ORDER BY revision DESC LIMIT 1
    """),
                params,
            )
        )
        .mappings()
        .one_or_none()
    )
    if last and last.supplier_line == body.line and last.amount == body.micros:
        return await _line_response(session, original)
    if body.revision != original.revision:
        raise HTTPException(409, "账单已更新，请重新核对后再提交")
    if last and last.submitted_by == actor.subject:
        raise HTTPException(409, "更正需另一位有复核权限的人员登记新凭证")
    saved = await session.scalar(
        text("""
        INSERT INTO supplier_charge(reference,revision,channel,supplier_line,amount,submitted_by)
        VALUES(:ref,:version,:channel,:line,:amount,:operator)
        ON CONFLICT DO NOTHING RETURNING revision
    """),
        {
            **params,
            "version": body.revision + 1,
            "line": body.line,
            "amount": body.micros,
            "operator": actor.subject,
        },
    )
    if not saved:
        raise HTTPException(409, "该渠道账单行号已用，请核对上游凭证或提供更正单号")
    await closing.recheck(session, today, only_day=body.day)
    updated = (await session.execute(query, params)).mappings().one()
    await audit.append(
        session,
        actor,
        "closing.supplier",
        "closing",
        body.reference,
        after={
            "day": body.day.isoformat(),
            "revision": saved,
            "line": body.line,
            "cost_micros": body.micros,
            "result": updated.result,
        },
    )
    response = await _line_response(session, updated)
    await session.commit()
    return response


async def _line_response(session: SessionDep, row: RowMapping) -> ClosingRow:
    ticket = closing.case_id(row["org"], row["reference"])
    exists = await session.scalar(
        text("SELECT id FROM support_ticket WHERE id=:id"), {"id": ticket}
    )
    return ClosingRow.model_validate(dict(row, ticket_id=str(ticket) if exists else None))
