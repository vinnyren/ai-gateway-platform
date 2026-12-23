"""授信、月结账单与逾期 API（方案 5.9、7.4）。

授信设置、账单核销、逾期豁免都走通用审批（/api/v1/approvals/{id}/approve）。
"""

import asyncio
import io
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, Response, status
from openpyxl import Workbook
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.statements import Period, is_overdue
from portal_api import approvals, credit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import (
    ApprovalOut,
    CreditSetIn,
    GraceDaysIn,
    GraceDaysOut,
    StatementOut,
    StatementSettleIn,
    WaiverIn,
)
from portal_api.credit import (
    CREDIT_SET,
    OVERDUE_WAIVER,
    STATEMENT_SETTLE,
    grace_days,
    load_statement,
    set_grace_days,
    today_bj,
    usage_by_model,
)
from portal_api.customer import load_org
from portal_api.models import (
    Approval,
    CustomerOrg,
    MonthlyStatement,
    StatementPayment,
)

router = APIRouter(prefix="/api/v1", tags=["credit"])

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def _submit(
    session: SessionDep,
    actor: ActorDep,
    kind: approvals.ApprovalKind,
    target_id: str,
    raw: dict[str, object],
    reason: str,
) -> Approval:
    try:
        payload = approvals.parse_payload(kind, raw)
        approval = await approvals.submit(session, actor, kind, target_id, payload, reason)
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()
    return approval


@router.post(
    "/customer-orgs/{org_id}/credit-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_credit(
    org_id: uuid.UUID,
    body: CreditSetIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *CREDIT_SET.submit_permission)
    return await _submit(
        session,
        actor,
        CREDIT_SET,
        str(org_id),
        {
            "credit_limit_micros": body.credit_limit_micros,
            "payment_terms_days": body.payment_terms_days,
        },
        body.reason,
    )


async def _statements(
    session: AsyncSession, rows: list[tuple[MonthlyStatement, str]], grace: int
) -> list[StatementOut]:
    today = today_bj()
    versions = {
        v.statement_id: v
        for v in await session.execute(
            text("""
      SELECT statement_id,max(revision) revision,
        sum(delta_micros) FILTER(WHERE account='paid') paid,
        sum(delta_micros) FILTER(WHERE account='gifted') gift
      FROM statement_revision WHERE statement_id=ANY(CAST(:ids AS uuid[])) GROUP BY statement_id
    """),
            {"ids": [s.id for s, _ in rows]},
        )
    }
    return [
        StatementOut.model_validate(bill).model_copy(
            update={
                "customer_org_name": name,
                "revision": versions[bill.id].revision if bill.id in versions else 1,
                "paid_adjustment": int(versions[bill.id].paid or 0) if bill.id in versions else 0,
                "gift_adjustment": int(versions[bill.id].gift or 0) if bill.id in versions else 0,
                "collection_stage": credit.collection_stage(bill, today, grace),
                "overdue": bill.status == "issued"
                and is_overdue(bill.due_date, today, grace, bill.waived_until),
            }
        )
        for bill, name in rows
    ]


@router.get("/customer-orgs/{org_id}/statements", response_model=list[StatementOut])
async def list_org_statements(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[StatementOut]:
    org = await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "statement", "read")
    bills = list(
        await session.scalars(
            select(MonthlyStatement)
            .where(MonthlyStatement.customer_org_id == org_id)
            .order_by(MonthlyStatement.period.desc())
        )
    )

    return await _statements(session, [(b, org.name) for b in bills], await grace_days(session))


@router.get("/statements", response_model=list[StatementOut])
async def list_statements(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[StatementOut]:
    await require(request, session, principal, None, "statement", "read")
    query = (
        select(MonthlyStatement, CustomerOrg.name)
        .join(CustomerOrg, CustomerOrg.id == MonthlyStatement.customer_org_id)
        .order_by(MonthlyStatement.period.desc(), MonthlyStatement.due_date)
    )
    for name in ("status", "period"):
        wanted = request.query_params.get(name)
        if wanted:
            query = query.where(getattr(MonthlyStatement, name) == wanted)
    rows = await session.execute(query.limit(1000))
    return await _statements(
        session, [(bill, name) for bill, name in rows], await grace_days(session)
    )


@router.get("/statements/{statement_id}/export")
async def export_statement(
    statement_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> Response:
    """账单 Excel：账单信息、按模型的调用汇总、核销记录。开票线下人工处理。"""
    statement = await load_statement(session, statement_id)
    await require_org(request, session, principal, statement.customer_org_id, "statement", "read")
    return await statement_file(session, statement)


async def statement_file(session: AsyncSession, statement: MonthlyStatement) -> Response:
    org = await session.get(CustomerOrg, statement.customer_org_id)
    assert org is not None
    usage = statement.usage_summary
    if usage is None:  # 0016 迁移前出的账单已回填，这里只是兜底
        usage = await usage_by_model(
            session, statement.customer_org_id, statement.period_start, statement.period_end
        )
    payments = await session.scalars(
        select(StatementPayment)
        .where(StatementPayment.statement_id == statement.id)
        .order_by(StatementPayment.created_at)
    )
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "账单"

    def yuan(micros: int) -> float:
        return micros / 1_000_000

    for row in (
        ("客户组织", org.name),
        ("账期", statement.period),
        ("出账日", statement.issue_date.isoformat()),
        ("付款期限", statement.due_date.isoformat()),
        ("本期新增应收（元）", yuan(statement.charges_micros)),
        ("本期合计（含上期零头，元）", yuan(statement.total_micros)),
        ("应付（元）", yuan(statement.amount_due_micros)),
        ("已核销（元）", yuan(statement.paid_micros)),
        ("状态", "已结清" if statement.status == "settled" else "未结清"),
    ):
        sheet.append(row)
    revisions = (
        await session.execute(
            text("""
      SELECT revision,txn_id,created_at,account,delta_micros,memo FROM statement_revision
      WHERE statement_id=:bill ORDER BY revision
    """),
            {"bill": statement.id},
        )
    ).all()
    sheet.append(("账单编号", str(statement.id)))
    sheet.append(("修订版本", len(revisions) + 1))
    detail = book.create_sheet("调用汇总")
    detail.append(("模型", "调用次数", "消费金额（元，含余额与套餐支付部分）"))
    for line in usage:
        detail.append((line["model"], int(line["calls"]), yuan(int(line["bill_micros"]))))
    paid = book.create_sheet("核销记录")
    paid.append(("时间", "金额（元）", "银行流水号"))
    for payment in payments:
        paid.append(
            (
                payment.created_at.astimezone(UTC).isoformat(),
                yuan(payment.amount_micros),
                payment.bank_reference,
            )
        )
    if revisions:
        changes = book.create_sheet("修订差异")
        changes.append(("版本", "变更时间", "账户", "余额差额（元）", "流水号", "原因"))
        for rev in revisions:
            changes.append(
                (
                    rev.revision,
                    rev.created_at.isoformat(),
                    "实付" if rev.account == "paid" else "赠送",
                    yuan(rev.delta_micros),
                    str(rev.txn_id),
                    rev.memo,
                )
            )
            changes.cell(changes.max_row, 6).data_type = "s"
        for kind, label in (("paid", "实付"), ("gifted", "赠送")):
            sheet.append(
                (
                    label + "账户累计调整（元）",
                    yuan(sum(v.delta_micros for v in revisions if v.account == kind)),
                )
            )
        sheet.append(("说明", "余额调整另行入账，原应付、已核销及发票金额保持不变。"))
    return await workbook_response(
        book, f"statement-{statement.period}-{statement.customer_org_id}.xlsx"
    )


@router.get("/customer-orgs/{org_id}/statements/current/export")
async def export_current(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> Response:
    """生成本月已入账用量快照，无关授信模式，不生成应收或更改结算状态。"""
    org = await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "statement", "read")
    now = datetime.now(UTC)
    period = Period.of(today_bj(now))
    usage = await usage_by_model(session, org_id, period.start, now)
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "本月用量"
    sheet.append(("客户组织", org.name))
    sheet.append(("账期（北京时间）", str(period)))
    sheet.append(("统计截止（不含）", now.astimezone(period.start.tzinfo).isoformat()))
    sheet.append(("仅供核对已入账用量，不作为应收凭证",))
    sheet.append(("模型", "调用次数", "消费金额（元，含余额与套餐支付部分）"))
    for line in usage:
        sheet.append((line["model"], int(line["calls"]), int(line["bill_micros"]) / 1_000_000))
    for col, width in (("A", 42), ("B", 39), ("C", 46)):
        sheet.column_dimensions[col].width = width
    sheet.freeze_panes = "A6"
    return await workbook_response(book, f"current-{period}.xlsx")


async def workbook_response(book: Workbook, name: str) -> Response:
    buffer = io.BytesIO()
    # 组织名、模型与核销凭据都来自外部输入，写为文本，避免打开账单时执行公式。
    for tab in book.worksheets:
        for cells in tab.iter_rows():
            for cell in cells:
                if cell.data_type == "f":
                    cell.data_type = "s"
    await asyncio.to_thread(book.save, buffer)
    return Response(
        buffer.getvalue(),
        media_type=XLSX,
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="{name}"',
        },
    )


@router.post(
    "/statements/{statement_id}/settle-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_settle(
    statement_id: uuid.UUID,
    body: StatementSettleIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *STATEMENT_SETTLE.submit_permission)
    return await _submit(
        session,
        actor,
        STATEMENT_SETTLE,
        str(statement_id),
        {"received_micros": body.received_micros, "bank_reference": body.bank_reference},
        body.reason,
    )


@router.post(
    "/statements/{statement_id}/waiver-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_waiver(
    statement_id: uuid.UUID,
    body: WaiverIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *OVERDUE_WAIVER.submit_permission)
    return await _submit(
        session,
        actor,
        OVERDUE_WAIVER,
        str(statement_id),
        {"waived_until": body.waived_until.isoformat()},
        body.reason,
    )


@router.get("/billing-settings/overdue-grace-days", response_model=GraceDaysOut)
async def get_grace_days(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> GraceDaysOut:
    await require(request, session, principal, None, "statement", "read")
    return GraceDaysOut(days=await grace_days(session))


@router.put("/billing-settings/overdue-grace-days", response_model=GraceDaysOut)
async def put_grace_days(
    body: GraceDaysIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> GraceDaysOut:
    await require(request, session, principal, None, "statement", "configure")
    days = await set_grace_days(session, actor, body.days, body.note)
    await session.commit()
    return GraceDaysOut(days=days)
