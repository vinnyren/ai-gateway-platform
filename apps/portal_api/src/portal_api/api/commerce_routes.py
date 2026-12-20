"""客户账单与客服。发票只登记外部回执，试运行赔付申请复用双人审批。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.payments import Channel
from portal_api import approvals, audit, ledger
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.point_routes import _enabled
from portal_api.authz import allowed, roles_in
from portal_api.models import CustomerNotification
from portal_api.payments.base import PaymentChannelError
from portal_api.payments.local import LocalGateway
from portal_api.ticket_impact import SLAAssessment, SLATariff, TicketImpact, assess, measure

router = APIRouter()
SLA = {"critical": 1, "high": 4, "normal": 24}


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class InvoiceApplication(Form):
    request_id: uuid.UUID
    statement_id: uuid.UUID
    title: str = Field(min_length=1, max_length=160)


class InvoiceAction(Form):
    action: Literal["issue", "reject", "reverse_request", "reverse", "decline_reverse"]
    reference: str = Field(default="", max_length=100)
    note: str = Field(min_length=1, max_length=500)


class CustomerInvoice(BaseModel):
    id: uuid.UUID
    org: uuid.UUID
    org_name: str
    title: str
    period: str
    statement_id: uuid.UUID
    status: str
    micros: int
    receipt: str | None
    red_receipt: str | None
    net_micros: int
    note: str
    updated_at: datetime


class NewTicket(Form):
    request_id: uuid.UUID
    subject: str = Field(min_length=1, max_length=120)
    severity: Literal["critical", "high", "normal"]
    note: str = Field(min_length=1, max_length=2000)
    call_id: str | None = Field(default=None, min_length=1, max_length=200)
    statement_id: uuid.UUID | None = None


class TicketAction(Form):
    action: Literal["reply", "assign", "resolve", "reopen", "close", "compensate"]
    note: str = Field(min_length=1, max_length=2000)
    assignee: uuid.UUID | None = None
    tariff: SLATariff | None = None
    micros: int = Field(default=0, ge=0, le=10**10, strict=True)


class TicketMessage(BaseModel):
    action: str
    from_staff: bool
    note: str
    created_at: datetime


class SupportTicket(BaseModel):
    id: uuid.UUID
    org: uuid.UUID
    org_name: str
    subject: str
    severity: str
    status: str
    call_id: str | None
    period: str | None
    assignee: str | None
    due_at: datetime
    responded_at: datetime | None
    overdue: bool
    approval_id: uuid.UUID | None
    compensation_status: str | None
    assessment: SLAAssessment | None = None
    compensation_micros: int | None
    ledger_txn_id: uuid.UUID | None
    messages: list[TicketMessage]


class Operator(BaseModel):
    id: uuid.UUID
    label: str


class CommerceBoard(BaseModel):
    invoices: list[CustomerInvoice]
    tickets: list[SupportTicket]
    operators: list[Operator]
    can_handle: bool
    trial_enabled: bool
    local_receipts: bool = False


async def _handle(request: Request, session: AsyncSession, principal: PrincipalDep) -> bool:
    roles = await roles_in(session, principal, None)
    return any(
        allowed(request.app.state.enforcer, roles, obj, act)
        for obj, act in (("customer_org", "open"), ("payment", "credit_request"))
    )


async def _board(
    session: AsyncSession, org: uuid.UUID | None, *, manage: bool, trial: bool
) -> CommerceBoard:
    args = {"org": org}
    invoices = await session.execute(
        text("""
        SELECT i.id,i.org,o.name org_name,i.title,m.period,i.statement_id,i.status,i.micros,
               a.reference receipt,b.reference red_receipt,i.note,i.updated_at,
               coalesce(a.micros,0)+coalesce(b.micros,0) net_micros
        FROM customer_invoice i JOIN customer_org o ON i.org=o.id
        JOIN monthly_statement m ON (m.id,m.customer_org_id)=(i.statement_id,i.org)
        LEFT JOIN customer_invoice_receipt a ON a.invoice_id=i.id AND NOT a.red
        LEFT JOIN customer_invoice_receipt b ON b.invoice_id=i.id AND b.red
        WHERE cast(:org AS uuid) IS NULL OR i.org=:org
        ORDER BY i.updated_at DESC LIMIT 200
    """),
        args,
    )
    tickets = await session.execute(
        text("""
        SELECT t.id,t.org,o.name org_name,t.subject,t.severity,t.status,t.call_id,m.period,
               coalesce(s.username,CASE WHEN s.id IS NOT NULL THEN '服务专员' END) assignee,
               t.due_at,t.responded_at,coalesce(t.responded_at,now())>t.due_at overdue,
               t.approval_id,a.status compensation_status,assessment.report assessment,
               (a.payload->>'delta_micros')::bigint compensation_micros,l.id ledger_txn_id,
               (SELECT jsonb_agg(jsonb_build_object('action',e.action,'from_staff',e.from_staff,
                   'note',e.note,'created_at',e.created_at) ORDER BY e.id)
                FROM support_message e WHERE e.ticket=t.id) messages
        FROM support_ticket t JOIN customer_org o ON t.org=o.id
        LEFT JOIN monthly_statement m ON m.id=t.statement_id
        LEFT JOIN staff_account s ON s.id=t.assignee
        LEFT JOIN approval a ON a.id=t.approval_id
        LEFT JOIN ticket_assessment assessment ON assessment.approval_id=a.id
        LEFT JOIN ledger_txn l ON l.approval_id=t.approval_id AND l.customer_org_id=t.org
        WHERE cast(:org AS uuid) IS NULL OR t.org=:org
        ORDER BY t.status='closed', t.updated_at DESC LIMIT 200
    """),
        args,
    )
    operators = []
    if manage:
        rows = await session.execute(
            text("""
            SELECT id,coalesce(username,idp_subject) label FROM staff_account
            WHERE NOT disabled AND idp_roles
               && ARRAY['finance','platform_admin','operations']::varchar[]
            ORDER BY last_login_at DESC NULLS LAST LIMIT 200
        """)
        )
        operators = [Operator.model_validate(r) for r in rows.mappings()]
    return CommerceBoard(
        invoices=[CustomerInvoice.model_validate(r) for r in invoices.mappings()],
        tickets=[SupportTicket.model_validate(r) for r in tickets.mappings()],
        operators=operators,
        can_handle=manage,
        trial_enabled=trial,
    )


@router.get("/commerce")
async def commerce(
    request: Request, session: SessionDep, principal: PrincipalDep, org_id: uuid.UUID | None = None
) -> CommerceBoard:
    if org_id:
        await require_org(request, session, principal, org_id, "ledger", "read")
    else:
        await require(request, session, principal, None, "payment", "read")
    board = await _board(
        session,
        org_id,
        manage=org_id is None and await _handle(request, session, principal),
        trial=_enabled(request),
    )
    board.local_receipts = isinstance(
        request.app.state.payment_gateways.get(Channel.SANDBOX), LocalGateway
    )
    return board


async def _statement(session: AsyncSession, org: uuid.UUID, id_: uuid.UUID) -> int:
    due = await session.scalar(
        text("""
        SELECT amount_due_micros FROM monthly_statement
        WHERE customer_org_id=:org AND id=:id FOR UPDATE
    """),
        {"org": org, "id": id_},
    )
    if due is None:
        raise HTTPException(404, "未找到本组织月结账单")
    return int(due)


def _notice(session: AsyncSession, org: uuid.UUID, kind: str, title: str, note: str) -> None:
    session.add(CustomerNotification(customer_org_id=org, kind=kind, title=title, body=note))


@router.post("/customer-orgs/{org_id}/invoices")
async def invoice_apply(
    org_id: uuid.UUID,
    body: InvoiceApplication,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> uuid.UUID:
    await require_org(request, session, principal, org_id, "payment", "create_own")
    due = await _statement(session, org_id, body.statement_id)
    if due <= 0:
        raise HTTPException(409, "账单没有可开票金额")
    args = {
        "id": body.request_id,
        "org": org_id,
        "bill": body.statement_id,
        "title": body.title,
        "due": due,
    }
    created = await session.scalar(
        text("""
        INSERT INTO customer_invoice(id,org,statement_id,title,micros,status)
        VALUES(:id,:org,:bill,:title,:due,'requested') ON CONFLICT DO NOTHING RETURNING id
    """),
        args,
    )
    if not created:
        if not await session.scalar(
            text("""
            SELECT 1 FROM customer_invoice WHERE id=:id AND org=:org
                AND statement_id=:bill AND title=:title AND micros=:due
        """),
            args,
        ):
            raise HTTPException(409, "账单已有有效申请或请求号重复")
    else:
        await audit.append(
            session,
            actor,
            "invoice.request",
            "customer_invoice",
            str(body.request_id),
            after={"statement_id": str(body.statement_id), "micros": due},
        )
    await session.commit()
    return body.request_id


_TRANSITIONS = {
    "issue": ("requested", "issued"),
    "reject": ("requested", "rejected"),
    "reverse_request": ("issued", "reversing"),
    "reverse": ("reversing", "reversed"),
    "decline_reverse": ("reversing", "issued"),
}


@router.post("/customer-orgs/{org_id}/invoices/{invoice_id}")
async def invoice_action(
    org_id: uuid.UUID,
    invoice_id: uuid.UUID,
    body: InvoiceAction,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> uuid.UUID:
    if body.action == "reverse_request":
        await require_org(request, session, principal, org_id, "payment", "create_own")
    else:
        await require(request, session, principal, None, "payment", "credit_request")
    args = {"id": invoice_id, "org": org_id}
    row = (
        await session.execute(
            text("""
        SELECT * FROM customer_invoice WHERE id=:id AND org=:org FOR UPDATE
    """),
            args,
        )
    ).first()
    if row is None:
        raise HTTPException(404, "发票申请不存在")
    before, after = _TRANSITIONS[body.action]
    if row.status != before:
        raise HTTPException(409, "申请状态已变更，请刷新")
    if body.action in ("issue", "reverse"):
        if row.micros != await _statement(session, org_id, row.statement_id):
            raise HTTPException(409, "开票金额与账单不符")
        red = body.action == "reverse"
        service = request.app.state.payment_gateways.get(Channel.SANDBOX)
        if isinstance(service, LocalGateway) and not body.reference:
            try:
                body.reference = await service.invoice(str(invoice_id), row.micros, red)
            except PaymentChannelError as exc:
                raise HTTPException(502, "本地票据服务未确认，请核对原票后重试") from exc
        elif not body.reference or body.reference.startswith(("LOCAL-R-", "LOCAL-I-")):
            raise HTTPException(422, "请填写有效的外部票据回执号")
        elif red and str(
            await session.scalar(
                text(
                    "SELECT reference FROM customer_invoice_receipt "
                    "WHERE invoice_id=:id AND NOT red"
                ),
                args,
            )
        ).startswith("LOCAL-I-"):
            raise HTTPException(409, "本地原票须由原服务冲销")
        try:
            await session.execute(
                text("""
                INSERT INTO customer_invoice_receipt(reference,invoice_id,red,micros)
                VALUES(:ref,:id,:red,:micros)
            """),
                {
                    "ref": body.reference,
                    "id": invoice_id,
                    "red": red,
                    "micros": -row.micros if red else row.micros,
                },
            )
        except IntegrityError as e:
            raise HTTPException(409, "回执号已登记") from e
    await session.execute(
        text("""
        UPDATE customer_invoice SET status=:after,note=:note,updated_at=now() WHERE id=:id
    """),
        {**args, "after": after, "note": body.note},
    )
    await audit.append(
        session,
        actor,
        "invoice." + body.action,
        "customer_invoice",
        str(invoice_id),
        before={"status": before},
        after={"status": after, "reference": body.reference},
        note=body.note,
    )
    if body.action != "reverse_request":
        _notice(session, org_id, "invoice_updated", "发票申请处理结果", body.note)
    await session.commit()
    return invoice_id


async def _message(
    session: AsyncSession,
    ticket: uuid.UUID,
    actor: audit.Actor,
    action: str,
    note: str,
    staff: bool,
) -> None:
    await session.execute(
        text("""
        INSERT INTO support_message(ticket,action,note,from_staff) VALUES(:id,:act,:note,:staff)
    """),
        {"id": ticket, "act": action, "note": note, "staff": staff},
    )
    await audit.append(session, actor, "ticket." + action, "support_ticket", str(ticket))


@router.post("/customer-orgs/{org_id}/tickets")
async def ticket_open(
    org_id: uuid.UUID,
    body: NewTicket,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> uuid.UUID:
    await require_org(request, session, principal, org_id, "payment", "create_own")
    if body.statement_id:
        await _statement(session, org_id, body.statement_id)
    if body.call_id and not await session.scalar(
        text("""
        SELECT 1 FROM usage_record WHERE customer_org_id=:org AND call_id=:call LIMIT 1
    """),
        {"org": org_id, "call": body.call_id},
    ):
        raise HTTPException(404, "当前组织可查的计量流水中无此调用")
    args = {
        "id": body.request_id,
        "org": org_id,
        "subject": body.subject,
        "severity": body.severity,
        "call": body.call_id,
        "bill": body.statement_id,
        "due": datetime.now(UTC) + timedelta(hours=SLA[body.severity]),
    }
    created = await session.scalar(
        text("""
        INSERT INTO support_ticket(id,org,subject,severity,status,call_id,statement_id,due_at)
        VALUES(:id,:org,:subject,:severity,'open',:call,:bill,:due)
        ON CONFLICT DO NOTHING RETURNING id
    """),
        args,
    )
    if not created:
        if not await session.scalar(
            text("""
            SELECT 1 FROM support_ticket t JOIN support_message e ON e.ticket=t.id
            WHERE t.id=:id AND t.org=:org AND t.subject=:subject AND t.severity=:severity
            AND t.call_id IS NOT DISTINCT FROM :call AND t.statement_id IS NOT DISTINCT FROM :bill
            AND e.action='open' AND e.note=:note
        """),
            {**args, "note": body.note},
        ):
            raise HTTPException(409, "工单申请号重复")
    else:
        await _message(session, body.request_id, actor, "open", body.note, False)
    await session.commit()
    return body.request_id


@router.get("/customer-orgs/{org_id}/tickets/{ticket_id}/impact")
async def ticket_impact(
    org_id: uuid.UUID,
    ticket_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> TicketImpact:
    if actor.realm != "staff":
        raise HTTPException(403, "仅供客服核查")
    await require(request, session, principal, None, "payment", "read")
    result, _ = await measure(session, org_id, ticket_id)
    await audit.append(session, actor, "ticket.impact", "support_ticket", str(ticket_id))
    await session.commit()
    return result


@router.post("/customer-orgs/{org_id}/tickets/{ticket_id}")
async def ticket_action(
    org_id: uuid.UUID,
    ticket_id: uuid.UUID,
    body: TicketAction,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> uuid.UUID:
    staff = actor.realm == "staff"
    action = body.action
    if staff:
        await require(request, session, principal, None, "payment", "read")
        if action == "compensate":
            await require(request, session, principal, None, "ledger", "adjust_request")
            if not _enabled(request) and not body.tariff:
                raise HTTPException(403, "当前环境须使用失败调用测算赔付")
        elif not await _handle(request, session, principal) or action not in (
            "assign",
            "reply",
            "resolve",
        ):
            raise HTTPException(403, "未授权处理工单")
    else:
        await require_org(request, session, principal, org_id, "payment", "create_own")
        if action not in ("reply", "close", "reopen"):
            raise HTTPException(403, "仅客服可处理")
    args = {"id": ticket_id, "org": org_id}
    ticket = (
        await session.execute(
            text("""
        SELECT t.*,a.status AS approval_status FROM support_ticket t
        LEFT JOIN approval a ON a.id=t.approval_id
        WHERE t.id=:id AND t.org=:org FOR UPDATE OF t
    """),
            args,
        )
    ).first()
    if not ticket:
        raise HTTPException(404, "工单不存在")
    new_status = ticket.status
    owner = ticket.assignee
    approval_id = ticket.approval_id
    if new_status == "closed" or ((new_status == "resolved") != (action in ("close", "reopen"))):
        raise HTTPException(409, "工单状态已变化，请刷新")
    if action == "assign":
        owner = await session.scalar(
            text("""
            SELECT id FROM staff_account WHERE id=:id AND NOT disabled
            AND idp_roles && ARRAY['finance','platform_admin','operations']::varchar[]
        """),
            {"id": body.assignee},
        )
        if not owner:
            raise HTTPException(422, "请选择有效的客服人员")
        new_status = "working"
    elif action == "compensate":
        if ticket.status != "working" or ticket.approval_status in (
            "pending",
            "approved",
            "applied",
        ):
            raise HTTPException(409, "请先分派工单，已有有效赔付申请时不得重复发起")
        if body.micros <= 0 or body.micros % 10000:
            raise HTTPException(422, "赔付金额至少 0.01 元且须为整分")
        report = None
        memo = f"试运行工单赔付 {ticket_id}"
        if body.tariff:
            report, channel = await assess(session, org_id, ticket_id, body.tariff, body.micros)
            w = report.window
            t = report.tariff
            memo = (
                f"故障赔付 {ticket_id} · {w.minutes} 分钟 × {t.per_minute} 微元"
                f" + {w.failures} 次 × {t.per_failure} 微元，封顶 {t.ceiling} 微元"
            )
        payload = ledger.LedgerAdjust(account="gifted", delta_micros=body.micros, memo=memo)
        try:
            approval = await approvals.submit(
                session, actor, ledger.LEDGER_ADJUST, str(org_id), payload, body.note
            )
        except approvals.ApprovalError as e:
            raise HTTPException(e.code, str(e)) from e
        approval_id = approval.id
        if report:
            await session.execute(
                text("""
                INSERT INTO ticket_assessment(approval_id,ticket_id,org,model,channel_name,
                    first_failure,last_failure,report)
                VALUES (:approval,:id,:org,:model,:channel,:first,:last,CAST(:report AS jsonb))
            """),
                {
                    **args,
                    "approval": approval_id,
                    "channel": channel,
                    "first": report.window.first_failure,
                    "last": report.window.last_failure,
                    "model": report.model,
                    "report": report.model_dump_json(),
                },
            )
    elif action == "resolve":
        if not owner or ticket.approval_status == "pending":
            raise HTTPException(409, "请完成分派与待审赔付后再解决工单")
        new_status = "resolved"
    elif action == "close":
        new_status = "closed"
    elif action == "reopen":
        new_status = "working"
    elif staff and not owner:
        raise HTTPException(409, "请先分派工单")
    await session.execute(
        text("""
        UPDATE support_ticket SET status=:status,assignee=:owner,approval_id=:approval,
            responded_at=CASE WHEN :reply THEN coalesce(responded_at,now()) ELSE responded_at END,
            updated_at=now() WHERE id=:id
    """),
        {
            **args,
            "status": new_status,
            "owner": owner,
            "approval": approval_id,
            "reply": staff and action in ("reply", "resolve"),
        },
    )
    await _message(session, ticket_id, actor, action, body.note, staff)
    if staff:
        _notice(session, org_id, "ticket_updated", f"工单更新 · {ticket.subject}", body.note)
    await session.commit()
    return ticket_id
