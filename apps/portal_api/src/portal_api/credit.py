"""授信、月结账单与逾期停用（方案 5.9、7.4）。

- 授信设置（maker-checker）：运营（销售）发起，财务复核；批准后客户组织转为后付费，授信额度
  与付款期限生效。授信经 billing_sync 同步到网关，透支部分记入应收。
- 出账：`issue-statements` 在账期结束后为有应收科目的客户组织出月结账单，金额按累计应收推出
  （见 gw_domain.statements），同一组织同一账期只出一次，不允许倒序补出。
- 核销（maker-checker）：对公转账到账后财务发起、另一名财务复核，冲减应收；同一银行流水号
  在支付单与账单核销之间都只能用一次。
- 逾期停用：`overdue-guard` 对过了付款期限再宽限 N 天（平台参数，财务可改，默认 15 天）仍未
  结清、且不在豁免期内的账单，把所属组织置为「逾期停用」、授信额度降为零（原额度另存）。
  网关只放行 active 的组织，所以停用即拦截全部调用。结清或经审批豁免后恢复原授信与 active。
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.ledger import Account, statement_settle
from gw_domain.payments import check_amount
from gw_domain.plans import BILLING_TZ
from gw_domain.statements import (
    DEFAULT_OVERDUE_GRACE_DAYS,
    Period,
    StatementStatus,
    amounts,
    due_date,
    is_overdue,
)
from portal_api import (
    audit,
    bank_reference,
    billing_clock,
    closing,
    notifications,
    platform_settings,
    sms,
)
from portal_api.approvals import ApprovalError, ApprovalKind, register
from portal_api.ledger import post
from portal_api.models import (
    Approval,
    AuditLog,
    BillingMode,
    CustomerOrg,
    CustomerOrgStatus,
    LedgerAccount,
    LedgerEntry,
    LedgerTxn,
    LedgerTxnKind,
    MonthlyStatement,
    StatementPayment,
    UsageRecord,
)

logger = logging.getLogger("portal_api.credit")

SYSTEM_ACTOR = audit.Actor(subject="system:credit", realm="system")
OVERDUE_GRACE_DAYS = "overdue_grace_days"
MAX_CREDIT_MICROS = 10**15  # 10 亿元


def today_bj(now: datetime | None = None) -> date:
    return (now or billing_clock.now()).astimezone(BILLING_TZ).date()


def credit_state(org: CustomerOrg) -> dict[str, Any]:
    return {
        "status": org.status,
        "billing_mode": org.billing_mode,
        "credit_limit_micros": org.credit_limit_micros,
        "payment_terms_days": org.payment_terms_days,
        "suspended_credit_limit_micros": org.suspended_credit_limit_micros,
    }


def statement_state(statement: MonthlyStatement) -> dict[str, Any]:
    return {
        "period": statement.period,
        "amount_due_micros": statement.amount_due_micros,
        "paid_micros": statement.paid_micros,
        "due_date": statement.due_date.isoformat(),
        "status": statement.status,
        "waived_until": statement.waived_until.isoformat() if statement.waived_until else None,
    }


def _staff(approval: Approval) -> audit.Actor:
    assert approval.checker is not None
    return audit.Actor(subject=approval.checker, realm="staff")


def _uuid(target_id: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(target_id)
    except ValueError as exc:
        raise ApprovalError(404, f"{what} not found") from exc


async def _noop(*_args: object) -> None:
    return None


# ---- 平台参数 ----


async def grace_days(session: AsyncSession) -> int:
    return await platform_settings.get_int(session, OVERDUE_GRACE_DAYS, DEFAULT_OVERDUE_GRACE_DAYS)


async def set_grace_days(session: AsyncSession, actor: audit.Actor, days: int, note: str) -> int:
    return await platform_settings.set_int(
        session, actor, OVERDUE_GRACE_DAYS, days, DEFAULT_OVERDUE_GRACE_DAYS, note
    )


# ---- 逾期判定与恢复 ----


def collection_stage(bill: MonthlyStatement, today: date, grace: int) -> str:
    """以北京时间自然日为界。账单结清和有效豁免优先于催收。"""
    if bill.status != StatementStatus.ISSUED.value or bill.paid_micros >= bill.amount_due_micros:
        return ""
    if bill.waived_until and today <= bill.waived_until:
        return "waived"
    if is_overdue(bill.due_date, today, grace, bill.waived_until):
        return "suspend"
    if today > bill.due_date:
        return "limited"
    return "notice" if today >= bill.due_date - timedelta(days=3) else ""


async def restrict_new_access(session: AsyncSession, org_id: uuid.UUID) -> bool:
    # 不依赖后台任务运行时间。到期日之后、宽限期内保留既有访问。
    today = today_bj()
    return bool(await overdue_statements(session, org_id, today, 0))


async def _reminders(session: AsyncSession, org: CustomerOrg, today: date, grace: int) -> None:
    # 调用方持有组织行锁。同一账单同一阶段只生成一次站内信。
    for bill in await session.scalars(
        select(MonthlyStatement).where(
            MonthlyStatement.customer_org_id == org.id,
            MonthlyStatement.status == StatementStatus.ISSUED.value,
            MonthlyStatement.due_date <= today + timedelta(days=3),
        )
    ):
        stage = collection_stage(bill, today, grace)
        if stage not in ("limited", "notice"):
            continue
        action = "statement." + stage
        sent = await session.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.resource_type == "monthly_statement",
                AuditLog.resource_id == str(bill.id),
                AuditLog.action == action,
            )
            .limit(1)
        )
        if sent is not None:
            continue
        notice = await notifications.notify(
            session,
            org,
            "statement_" + stage,
            {"period": bill.period, "due_date": bill.due_date.isoformat()},
            by_email=False,
            by_sms=False,
        )
        await audit.append(
            session,
            SYSTEM_ACTOR,
            action,
            "monthly_statement",
            str(bill.id),
            after={"notification_id": str(notice.id), "stage": stage, "grace_days": grace},
        )


async def overdue_statements(
    session: AsyncSession, org_id: uuid.UUID, today: date, grace: int
) -> list[MonthlyStatement]:
    rows = await session.scalars(
        select(MonthlyStatement).where(
            MonthlyStatement.customer_org_id == org_id,
            MonthlyStatement.status == StatementStatus.ISSUED.value,
        )
    )
    return [s for s in rows if is_overdue(s.due_date, today, grace, s.waived_until)]


async def restore_if_clear(
    session: AsyncSession, actor: audit.Actor, org_id: uuid.UUID, today: date, note: str
) -> bool:
    """逾期停用的组织在没有逾期账单后恢复 active 与原授信额度。"""
    org = await session.get(CustomerOrg, org_id, with_for_update=True, populate_existing=True)
    if org is None or org.status != CustomerOrgStatus.OVERDUE_SUSPENDED:
        return False
    if await overdue_statements(session, org_id, today, await grace_days(session)):
        return False
    before = credit_state(org)
    org.status = CustomerOrgStatus.ACTIVE
    org.credit_limit_micros = org.suspended_credit_limit_micros or 0
    org.suspended_credit_limit_micros = None
    await session.flush()
    await audit.append(
        session,
        actor,
        "customer_org.overdue_restore",
        "customer_org",
        str(org.id),
        before=before,
        after=credit_state(org),
        note=note,
    )
    return True


@dataclass
class GuardRun:
    suspended: list[str] = field(default_factory=list)
    restored: list[str] = field(default_factory=list)


async def overdue_guard(
    sessionmaker: async_sessionmaker[AsyncSession], now: datetime | None = None
) -> GuardRun:
    """逾期停用与恢复，每个组织一个事务。"""
    today = today_bj(now)
    run = GuardRun()
    async with sessionmaker() as session:
        grace = await grace_days(session)
        open_orgs = set(
            await session.scalars(
                select(MonthlyStatement.customer_org_id)
                .where(MonthlyStatement.status == StatementStatus.ISSUED.value)
                .distinct()
            )
        )
        suspended_orgs = set(
            await session.scalars(
                select(CustomerOrg.id).where(
                    CustomerOrg.status == CustomerOrgStatus.OVERDUE_SUSPENDED
                )
            )
        )
    for org_id in sorted(open_orgs | suspended_orgs):
        async with sessionmaker() as session, session.begin():
            org = await session.get(CustomerOrg, org_id, with_for_update=True)
            assert org is not None
            overdue = await overdue_statements(session, org_id, today, grace)
            if not overdue and org.status == CustomerOrgStatus.ACTIVE:
                await _reminders(session, org, today, grace)
            if overdue and org.status == CustomerOrgStatus.ACTIVE:
                before = credit_state(org)
                org.suspended_credit_limit_micros = org.credit_limit_micros
                org.credit_limit_micros = 0
                org.status = CustomerOrgStatus.OVERDUE_SUSPENDED
                await session.flush()
                await audit.append(
                    session,
                    SYSTEM_ACTOR,
                    "customer_org.overdue_suspend",
                    "customer_org",
                    str(org.id),
                    before=before,
                    after=credit_state(org),
                    note="overdue statements: "
                    + ", ".join(f"{s.period} due {s.due_date}" for s in overdue)
                    + f"; grace {grace} days",
                )
                await notifications.notify(session, org, "overdue_suspended", {})
                run.suspended.append(str(org.id))
                logger.warning("customer org %s suspended for overdue statements", org.id)
            elif not overdue and await restore_if_clear(
                session, SYSTEM_ACTOR, org_id, today, "no overdue statements"
            ):
                run.restored.append(str(org.id))
    return run


# ---- 出账 ----


async def cumulative_receivable(session: AsyncSession, org_id: uuid.UUID, before: datetime) -> int:
    """截至 before 的累计应收：应收科目上除核销以外的全部分录之和（借方为正）。"""
    total = await session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount_micros), 0))
        .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
        .join(LedgerTxn, LedgerTxn.id == LedgerEntry.txn_id)
        .where(
            LedgerAccount.code == Account.ORG_RECEIVABLE.value,
            LedgerAccount.customer_org_id == org_id,
            LedgerTxn.kind != LedgerTxnKind.STATEMENT_SETTLE,
            LedgerTxn.created_at < before,
        )
    )
    return int(total or 0)


@dataclass
class StatementRun:
    period: str
    issued: list[str] = field(default_factory=list)  # 组织 id
    empty: int = 0  # 本期无应收变动、也没有可出的零头
    skipped: list[dict[str, str]] = field(default_factory=list)


async def issue_statements(
    sessionmaker: async_sessionmaker[AsyncSession],
    period: Period,
    now: datetime | None = None,
    *,
    scheduled: bool = False,
) -> StatementRun:
    now = now or billing_clock.now()
    if period.end > now:
        raise ValueError(f"period {period} has not ended yet")
    run = StatementRun(str(period))
    async with sessionmaker() as session:
        accounts = select(LedgerAccount.customer_org_id).where(
            LedgerAccount.code == Account.ORG_RECEIVABLE.value
        )
        if scheduled:
            # 新开户不追跑开户前月份。迁入的历史应收仍要检查，手动补账保留完整倒序校验。
            history = (
                select(LedgerEntry.txn_id)
                .join(LedgerTxn, LedgerTxn.id == LedgerEntry.txn_id)
                .where(
                    LedgerEntry.account_id == LedgerAccount.id, LedgerTxn.created_at < period.end
                )
                .exists()
            )
            accounts = accounts.join(
                CustomerOrg, CustomerOrg.id == LedgerAccount.customer_org_id
            ).where((CustomerOrg.created_at < period.end) | history)
        org_ids = list(await session.scalars(accounts.order_by(LedgerAccount.customer_org_id)))
    for org_id in org_ids:
        assert org_id is not None
        try:
            async with sessionmaker() as session, session.begin():
                result = await _issue_one(session, org_id, period)
        except IntegrityError:  # 并发重复执行：另一边已出账
            result = "exists"
        if result == "issued":
            run.issued.append(str(org_id))
        elif result == "empty":
            run.empty += 1
        elif result != "exists":
            run.skipped.append({"customer_org_id": str(org_id), "reason": result})
    return run


async def usage_by_model(
    session: AsyncSession, org_id: uuid.UUID, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    """[start, end) 内按模型的调用次数与消费金额（含余额与套餐支付部分）。"""
    rows = await session.execute(
        select(
            UsageRecord.model,
            func.count(),
            func.coalesce(func.sum(UsageRecord.bill_micros), 0),
        )
        .where(
            UsageRecord.customer_org_id == org_id,
            UsageRecord.occurred_at >= start,
            UsageRecord.occurred_at < end,
        )
        .group_by(UsageRecord.model)
        .order_by(UsageRecord.model)
    )
    return [
        {"model": model, "calls": int(calls), "bill_micros": int(bill)}
        for model, calls, bill in rows
    ]


async def _issue_one(session: AsyncSession, org_id: uuid.UUID, period: Period) -> str:
    org = await session.get(CustomerOrg, org_id, with_for_update=True)
    assert org is not None
    existing = await session.scalar(
        select(MonthlyStatement.period)
        .where(MonthlyStatement.customer_org_id == org_id, MonthlyStatement.period >= str(period))
        .order_by(MonthlyStatement.period.desc())
        .limit(1)
    )
    if existing == str(period):
        return "exists"
    if existing is not None:
        return f"a later statement ({existing}) already exists"
    if await closing.blocked(session, org_id, period.last_day):
        return "日对账差异未解除，暂停出账"
    cumulative = await cumulative_receivable(session, org_id, period.end)
    charges = cumulative - await cumulative_receivable(session, org_id, period.start)
    billed = await session.scalar(
        select(func.coalesce(func.sum(MonthlyStatement.amount_due_micros), 0)).where(
            MonthlyStatement.customer_org_id == org_id
        )
    )
    result = amounts(cumulative, int(billed or 0))
    if charges == 0 and result.amount_due_micros == 0:
        return "empty"
    settled = result.amount_due_micros == 0
    statement = MonthlyStatement(
        customer_org_id=org_id,
        period=str(period),
        period_start=period.start,
        period_end=period.end,
        charges_micros=charges,
        cumulative_micros=cumulative,
        total_micros=result.total_micros,
        amount_due_micros=result.amount_due_micros,
        paid_micros=0,
        issue_date=period.issue_date,
        due_date=due_date(period.issue_date, org.payment_terms_days),
        status=(StatementStatus.SETTLED if settled else StatementStatus.ISSUED).value,
        settled_at=billing_clock.now() if settled else None,
        # 明细只留 90 天（方案 11.3），汇总随账单存下，之后导出不再依赖明细
        usage_summary=await usage_by_model(session, org_id, period.start, period.end),
    )
    session.add(statement)
    await session.flush()
    await audit.append(
        session,
        SYSTEM_ACTOR,
        "monthly_statement.issue",
        "monthly_statement",
        str(statement.id),
        after={**statement_state(statement), "customer_org_id": str(org_id)},
    )
    if not settled:
        await notifications.notify(
            session,
            org,
            "statement_issued",
            {
                "period": str(period),
                "amount": sms.yuan(statement.amount_due_micros),
                "due_date": statement.due_date.isoformat(),
            },
        )
    return "issued"


async def load_statement(
    session: AsyncSession, statement_id: uuid.UUID, *, lock: bool = False
) -> MonthlyStatement:
    statement = await session.get(
        MonthlyStatement, statement_id, with_for_update=lock, populate_existing=lock
    )
    if statement is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "statement not found")
    return statement


# ---- 授信设置（maker-checker）----


class CreditSet(BaseModel):
    credit_limit_micros: int = Field(ge=0, le=MAX_CREDIT_MICROS)
    payment_terms_days: int = Field(ge=0, le=180)


async def _org_snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    org = await session.get(CustomerOrg, _uuid(target_id, "customer org"))
    if org is None:
        raise ApprovalError(404, "customer org not found")
    if org.status in (CustomerOrgStatus.CLOSED, CustomerOrgStatus.OVERDUE_SUSPENDED):
        raise ApprovalError(409, f"customer org is {org.status}")
    return credit_state(org)


async def _set_credit(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, CreditSet)
    org = await session.get(
        CustomerOrg,
        _uuid(approval.target_id, "customer org"),
        with_for_update=True,
        populate_existing=True,
    )
    if org is None:
        raise ApprovalError(404, "customer org not found")
    if org.status in (CustomerOrgStatus.CLOSED, CustomerOrgStatus.OVERDUE_SUSPENDED):
        raise ApprovalError(409, f"customer org is {org.status}")
    before = credit_state(org)
    org.billing_mode = BillingMode.POSTPAID
    if payload.credit_limit_micros > org.credit_limit_micros and await restrict_new_access(
        session, org.id
    ):
        raise ApprovalError(409, "账单已过付款期限，结清或获批宽限后才可提高授信。")
    org.credit_limit_micros = payload.credit_limit_micros
    org.payment_terms_days = payload.payment_terms_days
    await session.flush()
    return before, credit_state(org)


CREDIT_SET = register(
    ApprovalKind(
        type="credit_set",
        target_type="customer_org",
        payload_model=CreditSet,
        submit_permission=("credit", "request"),
        decide_permission=("credit", "approve"),
        snapshot=_org_snapshot,
        apply=_set_credit,
        project=_noop,
        department_of=lambda _target: None,
    )
)


# ---- 账单核销（maker-checker）----


class StatementSettle(BaseModel):
    received_micros: int = Field(gt=0)
    bank_reference: str = Field(min_length=1, max_length=128)


async def _open_statement(session: AsyncSession, target_id: str) -> MonthlyStatement:
    statement = await session.get(
        MonthlyStatement,
        _uuid(target_id, "statement"),
        with_for_update=True,
        populate_existing=True,
    )
    if statement is None:
        raise ApprovalError(404, "statement not found")
    if statement.status != StatementStatus.ISSUED.value:
        raise ApprovalError(409, f"statement is {statement.status}")
    return statement


async def _statement_snapshot(session: AsyncSession, target_id: str) -> dict[str, Any]:
    statement = await session.get(MonthlyStatement, _uuid(target_id, "statement"))
    if statement is None:
        raise ApprovalError(404, "statement not found")
    if statement.status != StatementStatus.ISSUED.value:
        raise ApprovalError(409, f"statement is {statement.status}")
    return statement_state(statement)


async def _settle(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, StatementSettle)
    try:
        check_amount(payload.received_micros)
    except ValueError as exc:
        raise ApprovalError(422, str(exc)) from exc
    statement = await _open_statement(session, approval.target_id)
    outstanding = statement.amount_due_micros - statement.paid_micros
    if payload.received_micros > outstanding:
        raise ApprovalError(422, f"received exceeds the outstanding amount ({outstanding} micros)")
    if not await bank_reference.claim(session, payload.bank_reference):
        raise ApprovalError(409, "this bank reference is already used")
    before = statement_state(statement)
    posted = await post(
        session,
        statement_settle(
            statement.customer_org_id, payload.received_micros, Account.CLEARING_BANK_TRANSFER
        ),
        kind=LedgerTxnKind.STATEMENT_SETTLE,
        idempotency_key=f"approval:{approval.id}",
        actor=approval.checker or "",
        customer_org_id=statement.customer_org_id,
        approval_id=approval.id,
        memo=f"statement {statement.period} {payload.bank_reference}",
    )
    session.add(
        StatementPayment(
            statement_id=statement.id,
            amount_micros=payload.received_micros,
            bank_reference=payload.bank_reference,
            ledger_txn_id=posted.txn_id,
            approval_id=approval.id,
        )
    )
    statement.paid_micros += payload.received_micros
    if statement.paid_micros == statement.amount_due_micros:
        statement.status = StatementStatus.SETTLED.value
        statement.settled_at = billing_clock.now()
    await session.flush()
    await restore_if_clear(
        session,
        _staff(approval),
        statement.customer_org_id,
        today_bj(),
        f"statement {statement.period} settled",
    )
    return before, statement_state(statement)


STATEMENT_SETTLE = register(
    ApprovalKind(
        type="statement_settle",
        target_type="monthly_statement",
        payload_model=StatementSettle,
        submit_permission=("statement", "settle_request"),
        decide_permission=("statement", "settle_approve"),
        snapshot=_statement_snapshot,
        apply=_settle,
        project=_noop,
        department_of=lambda _target: None,
    )
)


# ---- 逾期豁免（maker-checker，方案 5.10「冻结解除」）----


class OverdueWaiver(BaseModel):
    waived_until: date


async def _waive(
    session: AsyncSession, approval: Approval, payload: BaseModel
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert isinstance(payload, OverdueWaiver)
    today = today_bj()
    if not today <= payload.waived_until <= today + timedelta(days=90):
        raise ApprovalError(422, "waived_until must be within the next 90 days")
    statement = await _open_statement(session, approval.target_id)
    before = statement_state(statement)
    statement.waived_until = payload.waived_until
    await session.flush()
    await restore_if_clear(
        session,
        _staff(approval),
        statement.customer_org_id,
        today,
        f"statement {statement.period} waived until {payload.waived_until}",
    )
    return before, statement_state(statement)


OVERDUE_WAIVER = register(
    ApprovalKind(
        type="overdue_waiver",
        target_type="monthly_statement",
        payload_model=OverdueWaiver,
        submit_permission=("statement", "waive_request"),
        decide_permission=("statement", "waive_approve"),
        snapshot=_statement_snapshot,
        apply=_waive,
        project=_noop,
        department_of=lambda _target: None,
    )
)
