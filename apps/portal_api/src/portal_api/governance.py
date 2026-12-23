"""内控月度分摊。只生成内部成本清单，不操作客户账本和预算。

复核前按部门与渠道核验供应商账单，复核后保留证据。过账后只读已冻结的分摊。
"""

import csv
import hashlib
import io
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal, Self
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from gw_domain.money import MICRO_PER_YUAN
from portal_api import audit, billing_clock
from portal_api.cost_report import yuan
from portal_api.invoice import (
    DEMO,
    MAX_MICROS,
    Amount,
    GroupCheck,
    InvoiceLine,
    Tolerance,
    reconcile,
)
from portal_api.invoice import AllocationRow as AllocationRow
from portal_api.invoice import allocate as allocate
from portal_api.models import (
    AuditLog,
    Department,
    GovernanceInvoiceLine,
    GovernanceReceipt,
    Project,
)

RULE = "department-channel-v2"
TOLERANCE = "governance_tolerance"
MONTHLY = "governance_month"
RETENTION = "governance_retention"
# 月份的参数均由路由校验。只读部门用量，同成本报表的日汇总及报表时区。
_SQL = """
SELECT principal_id, project_id, model, channel_id, sum(calls) AS total_calls,
       sum(cost_missing_calls) AS missing_calls,
       sumIf(calls, isNull(cost_missing_calls)) AS unknown_calls,
       sum(cost_micros) AS amount, toString(max(computed_at)) AS last_update,
       toString(groupBitXor(cityHash64(day, token_id, employee_id, calls, failed_calls,
           input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens,
           cost_micros, ifNull(toString(cost_missing_calls), 'unknown')))) AS detail_version
FROM usage_daily FINAL
WHERE principal_kind = 'department' AND day >= {start:Date} AND day < {end:Date}
GROUP BY principal_id, project_id, model, channel_id
ORDER BY principal_id, project_id, model, channel_id
"""


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    note: str = Field(min_length=1, max_length=2000)


class FeeBasis(BaseModel):
    """独立于推理费的当月平台运营费，按已有调用的部门分摊。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    amount: Amount
    basis: Literal["equal", "fixed", "usage"]
    bps: dict[str, int] = Field(default_factory=dict, max_length=5000)

    @model_validator(mode="after")
    def validate_rule(self) -> Self:
        if Decimal(self.amount) <= 0:
            raise ValueError("运营费必须为正数")
        if self.basis == "fixed":
            if min(self.bps.values(), default=-1) < 0 or sum(self.bps.values()) != 10000:
                raise ValueError("各部门基点必须非负且合计 10000")
        elif self.bps:
            raise ValueError("仅固定比例可指定基点")
        return self


class SharedFee(FeeBasis):
    voucher: str = Field(min_length=1, max_length=120)


class FeePreview(FeeBasis):
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class FeeShare(BaseModel):
    department_id: str
    department: str
    weight: int
    amount_yuan: str


def distribute(fee: FeeBasis, rows: list[AllocationRow]) -> list[FeeShare]:
    names = {r.department_id: r.department for r in rows}
    # 部门已核实但未挂项目的调用只参与部门级预览，正式分摊仍须完整归属。
    preview = isinstance(fee, FeePreview)
    if not names or any(
        r.cost_micros < 0
        or r.missing_calls
        or r.unknown_calls
        or (
            r.issue
            and not (preview and r.department_id and not r.project_id and r.issue == "未标记项目")
        )
        for r in rows
    ):
        raise HTTPException(409, "请先核对部门归属与成本")
    if fee.basis == "fixed" and names.keys() != fee.bps.keys():
        raise HTTPException(409, "按本月全部用量部门填写分摊比例")
    costs = {k: 0 for k in names}
    for row in rows:
        costs[row.department_id] += row.cost_micros
    keys = sorted(names)
    weights = [
        fee.bps[k] if fee.basis == "fixed" else costs[k] if fee.basis == "usage" else 1
        for k in keys
    ]
    if not sum(weights):
        raise HTTPException(409, "无可用的分摊依据")
    amounts = allocate(weights, int(Decimal(fee.amount) * MICRO_PER_YUAN))
    return [
        FeeShare(department_id=k, department=names[k], weight=w, amount_yuan=yuan(v))
        for k, w, v in zip(keys, weights, amounts, strict=True)
    ]


class InvoiceIn(ReviewIn):
    shared_fee: SharedFee | None = None
    reference: str = Field(min_length=1, max_length=200)
    amount_yuan: Amount | None = None
    lines: list[InvoiceLine] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.amount_yuan is not None:
            if self.lines or Decimal(self.amount_yuan) <= 0:
                raise ValueError("单组试算须仅提交正总额")
            return self
        if not self.lines or not 0 < sum(line.micros for line in self.lines) <= MAX_MICROS:
            raise ValueError("账单行折算合计无效")
        keys = {(*line.basis, line.line_no) for line in self.lines}
        if len(keys) != len(self.lines):
            raise ValueError("供应商、合同版本和币种相同的凭证行号不可重复")
        if len({(i.group, i.basis) for i in self.lines}) != len({i.group for i in self.lines}):
            raise ValueError("同部门同渠道不能混用供应商、合同版本或币种")
        return self


class ToleranceIn(ReviewIn):
    reference: str = Field(min_length=1, max_length=100)
    basis_points: int = Field(strict=True, ge=0, le=10000)


class ReceiptIn(ReviewIn):
    receipt_id: str = Field(min_length=1, max_length=100)
    reverses: str | None = Field(default=None, min_length=1, max_length=100)


class CostDecisionIn(ReviewIn):
    decision: Literal["approve", "dispute"]


class Evidence(BaseModel):
    id: int
    actor: str
    occurred_at: datetime
    note: str | None


class Reconciliation(BaseModel):
    shared_fee: SharedFee | None = None
    reference: str
    invoice_micros: int
    submitted_by: str
    fingerprint: str
    stage: Literal["submitted", "disputed", "approved"]
    lines: list[InvoiceLine] = Field(default_factory=list)
    cutoff: datetime | None = None


class MonthlyGovernance(BaseModel):
    shared_fee: SharedFee | None = None
    shares: list[FeeShare] = Field(default_factory=list)
    month: str
    timezone: str
    rule: str
    computed_at: datetime | None
    revision: str
    fingerprint: str
    stage: Literal["showback", "submitted", "disputed", "approved", "stale", "posted", "reversed"]
    groups: list[GroupCheck]
    tolerance: Tolerance
    cutoff: datetime | None
    detail_version: str
    receipt_id: str | None = None
    reversal_id: str | None = None
    approval_id: int | None = None
    rows: list[AllocationRow]
    total_yuan: str
    missing_calls: int
    unknown_calls: int
    allocated_yuan: list[str]
    isolated_yuan: str
    coverage_percent: str | None
    invoice_yuan: str | None
    reference: str | None
    submitted_by: str | None
    difference_yuan: str | None
    difference_percent: str | None
    blockers: list[str]
    latest: Evidence | None


def digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(data.encode()).hexdigest()


async def latest_event(session: AsyncSession, resource: str, key: str) -> AuditLog | None:
    return await session.scalar(
        select(AuditLog)
        .where(AuditLog.resource_type == resource, AuditLog.resource_id == key)
        .order_by(AuditLog.id.desc())
        .limit(1)
    )


async def lock(session: AsyncSession, key: str) -> None:
    # 同一月份的提交、复核和导出串行，首次提交时也适用。留存复核另有合规锁。
    await session.execute(text("SELECT pg_advisory_xact_lock(7151, hashtext(:key))"), {"key": key})


def check_revision(received: str, current: str) -> None:
    if received != current:
        raise HTTPException(409, "依据已变化，请刷新后重试")


def summarize(
    month: str,
    timezone: str,
    rows: list[AllocationRow],
    computed_at: datetime | None,
    closed: bool,
    event: AuditLog | None,
    policy: Tolerance = DEMO,
) -> MonthlyGovernance:
    detail_version = digest([r.model_dump() for r in rows])
    fingerprint = digest([RULE, month, timezone, detail_version, policy.model_dump()])
    total = sum(r.cost_micros for r in rows)
    isolated = sum(r.cost_micros for r in rows if r.issue)
    blockers = []
    if not closed:
        blockers.append("账期尚未结束")
    if total <= 0 or any(r.cost_micros < 0 for r in rows):
        blockers.append("账期无正成本或存在负成本")
    missing = sum(r.missing_calls for r in rows)
    unknown = sum(r.unknown_calls for r in rows)
    if missing:
        blockers.append(f"{missing} 次调用未上报成本")
    if unknown:
        blockers.append(f"{unknown} 次调用缺少成本上报状态，请核实明细并重算")
    if any(r.issue for r in rows):
        blockers.append("存在未归属的用量，请核实部门和项目后重算")
    rec = Reconciliation.model_validate(event.after) if event else None
    invoice = rec.invoice_micros if rec else None
    stale = rec is not None and rec.fingerprint != fingerprint
    groups, allocated = reconcile(rows, rec.lines if rec else [], invoice, policy)
    if stale:
        blockers.append("用量、归属或容差制度已变化，请重新提交对账")
    if not invoice:
        blockers.append("待录入供应商账单")
    else:
        blockers.extend(
            f"{group.department} / {group.channel_id} {group.issue}"
            for group in groups
            if group.issue
        )
    if rec and rec.stage == "disputed":
        blockers.append("存在异议，请核查后重新提交对账")
    return MonthlyGovernance(
        shared_fee=rec.shared_fee if rec else None,
        shares=distribute(rec.shared_fee, rows) if rec and rec.shared_fee and not stale else [],
        allocated_yuan=[] if blockers else allocated,
        groups=groups,
        tolerance=policy,
        cutoff=rec.cutoff if rec else None,
        detail_version=detail_version,
        approval_id=event.id if event and rec and rec.stage == "approved" and not stale else None,
        missing_calls=missing,
        unknown_calls=unknown,
        month=month,
        timezone=timezone,
        rule=RULE,
        computed_at=computed_at,
        revision=digest([fingerprint, event.id if event else None]),
        fingerprint=fingerprint,
        stage="stale" if stale else rec.stage if rec else "showback",
        rows=rows,
        total_yuan=yuan(total),
        isolated_yuan=yuan(isolated),
        coverage_percent=f"{Decimal(total - isolated) * 100 / total:.4f}" if total > 0 else None,
        invoice_yuan=yuan(invoice) if invoice else None,
        reference=rec.reference if rec else None,
        submitted_by=rec.submitted_by if rec else None,
        difference_yuan=yuan(total - invoice) if invoice else None,
        difference_percent=f"{Decimal(abs(total - invoice)) * 100 / invoice:.6f}"
        if invoice
        else None,
        blockers=blockers,
        latest=Evidence.model_validate(event, from_attributes=True) if event else None,
    )


async def monthly(
    session: AsyncSession, ch: ClickHouse | None, month: str, timezone: str
) -> MonthlyGovernance:
    event = await latest_event(session, MONTHLY, month)
    if event and event.action in {"governance.posted", "governance.reversed"}:
        assert event.after
        frozen = MonthlyGovernance.model_validate(event.after["snapshot"])
        frozen.latest = Evidence.model_validate(event, from_attributes=True)
        frozen.revision = digest([frozen.fingerprint, event.id])
        return frozen
    rule = await latest_event(session, TOLERANCE, month)
    policy = (
        Tolerance.model_validate({**rule.after, "version": rule.id})
        if rule and rule.after
        else DEMO
    )
    if ch is None:
        raise HTTPException(503, "未配置用量库")
    start = date.fromisoformat(month + "-01")
    end = date(start.year + start.month // 12, start.month % 12 + 1, 1)
    try:
        raw = await ch.query(_SQL, {"start": start.isoformat(), "end": end.isoformat()})
    except (ClickHouseError, httpx.HTTPError) as exc:
        raise HTTPException(503, "用量库暂不可用") from exc
    depts = {str(d.id): d.name for d in await session.scalars(select(Department))}
    projects = {
        (str(p.department_id), str(p.id)): p.name for p in await session.scalars(select(Project))
    }
    rows = []
    for item in raw:
        dept, project = item["principal_id"], item["project_id"]
        issue = None
        if dept not in depts:
            issue = "部门不存在"
        elif not project:
            issue = "未标记项目"
        elif (dept, project) not in projects:
            issue = "项目不存在或跨部门"
        rows.append(
            AllocationRow(
                department_id=dept,
                department=depts.get(dept, dept or "未归属部门"),
                project_id=project,
                project=projects.get((dept, project), project or "未归属项目"),
                model=item["model"],
                channel_id=item["channel_id"],
                calls=int(item["total_calls"]),
                cost_micros=int(item["amount"]),
                missing_calls=int(item["missing_calls"] or 0),
                unknown_calls=int(item["unknown_calls"]),
                issue=issue,
                detail_version=item["detail_version"],
            )
        )
    computed = max(
        (datetime.fromisoformat(r["last_update"]).replace(tzinfo=UTC) for r in raw), default=None
    )
    return summarize(
        month,
        timezone,
        rows,
        computed,
        end <= billing_clock.now().astimezone(ZoneInfo(timezone)).date(),
        event,
        policy,
    )


def transition(
    report: MonthlyGovernance, body: InvoiceIn | CostDecisionIn, actor: str
) -> Reconciliation:
    check_revision(body.revision, report.revision)
    if report.stage in {"posted", "reversed"}:
        raise HTTPException(409, "已过账月份只能关联冲正")
    if isinstance(body, InvoiceIn):
        if report.stage == "approved":
            raise HTTPException(409, "已复核的清单须先登记异议")
        expected = {row.group for row in report.rows}
        if body.amount_yuan is not None:
            if len(expected) != 1 or report.tolerance.version:
                raise HTTPException(409, "多组对账或正式制度必须逐组提交账单行")
            amount = int(Decimal(body.amount_yuan) * MICRO_PER_YUAN)
        else:
            if {line.group for line in body.lines} != expected:
                raise HTTPException(409, "账单行必须覆盖且仅覆盖本月的部门和渠道")
            amount = sum(line.micros for line in body.lines)
        if body.shared_fee:
            distribute(body.shared_fee, report.rows)
        return Reconciliation(
            shared_fee=body.shared_fee,
            reference=body.reference,
            invoice_micros=amount,
            lines=body.lines,
            cutoff=report.computed_at,
            submitted_by=actor,
            fingerprint=report.fingerprint,
            stage="submitted",
        )
    if report.stage not in {"submitted", "approved"}:
        raise HTTPException(409, "请先提交最新对账")
    if body.decision == "approve":
        if report.stage != "submitted" or report.blockers:
            raise HTTPException(409, "未满足复核条件")
        if report.submitted_by == actor:
            raise HTTPException(403, "提交人与复核人必须不同")
    assert report.reference and report.invoice_yuan and report.submitted_by
    return Reconciliation(
        shared_fee=report.shared_fee,
        reference=report.reference,
        lines=[line for group in report.groups for line in group.lines],
        cutoff=report.computed_at,
        invoice_micros=int(Decimal(report.invoice_yuan) * MICRO_PER_YUAN),
        submitted_by=report.submitted_by,
        fingerprint=report.fingerprint,
        stage="approved" if body.decision == "approve" else "disputed",
    )


async def record(
    session: AsyncSession,
    actor: audit.Actor,
    report: MonthlyGovernance,
    body: InvoiceIn | CostDecisionIn,
) -> None:
    rec = transition(report, body, actor.subject)
    event = await audit.append(
        session,
        actor,
        f"governance.{rec.stage}",
        MONTHLY,
        report.month,
        before={"event_id": report.latest.id if report.latest else None, "stage": report.stage},
        after=rec.model_dump(mode="json")
        | {
            "total_yuan": report.total_yuan,
            "isolated_yuan": report.isolated_yuan,
            "missing_calls": report.missing_calls,
            "unknown_calls": report.unknown_calls,
            "rule": report.rule,
            "timezone": report.timezone,
            "rows": len(report.rows),
            "detail_version": report.detail_version,
            "tolerance": report.tolerance.model_dump(),
            "shares": [r.model_dump() for r in report.shares] if rec.stage == "approved" else [],
            "allocation": report.allocated_yuan if rec.stage == "approved" else [],
            "details": [row.model_dump() for row in report.rows] if rec.stage == "approved" else [],
        },
        note=body.note,
    )

    if isinstance(body, InvoiceIn):
        session.add_all(
            GovernanceInvoiceLine(
                month=report.month,
                submission_id=event.id,
                supplier=line.supplier,
                contract_version=line.contract_version,
                currency=line.currency,
                line_no=line.line_no,
                detail=line.model_dump(),
            )
            for line in body.lines
        )


async def set_tolerance(
    session: AsyncSession, actor: audit.Actor, report: MonthlyGovernance, body: ToleranceIn
) -> None:
    check_revision(body.revision, report.revision)
    if report.stage in {"approved", "posted", "reversed"}:
        raise HTTPException(409, "已复核或已过账月份不能修改容差")
    await audit.append(
        session,
        actor,
        "governance.tolerance",
        TOLERANCE,
        report.month,
        before=report.tolerance.model_dump(),
        after={"reference": body.reference, "basis_points": body.basis_points},
        note=body.note,
    )


async def acknowledge(
    session: AsyncSession, actor: audit.Actor, report: MonthlyGovernance, body: ReceiptIn
) -> None:
    await lock(session, "receipt:" + body.receipt_id)
    request_hash = digest([report.month, body.model_dump()])
    previous = await session.get(GovernanceReceipt, body.receipt_id)
    if previous:
        if previous.request_hash != request_hash:
            raise HTTPException(409, "回执编号已用于不同操作")
        return
    check_revision(body.revision, report.revision)
    if body.reverses:
        if report.stage != "posted" or report.receipt_id != body.reverses:
            raise HTTPException(409, "冲正必须关联本月原过账回执")
        report.stage = "reversed"
        report.reversal_id = body.receipt_id
    else:
        if report.stage != "approved" or report.blockers or not report.tolerance.version:
            raise HTTPException(409, "仅正式制度下已复核的无差异超限清单可登记过账")
        report.stage = "posted"
        report.receipt_id = body.receipt_id
    assert report.invoice_yuan
    amount = int(Decimal(report.invoice_yuan) * MICRO_PER_YUAN) * (-1 if body.reverses else 1)
    event = await audit.append(
        session,
        actor,
        f"governance.{report.stage}",
        MONTHLY,
        report.month,
        before={"event_id": report.latest.id if report.latest else None},
        after={
            "snapshot": report.model_dump(mode="json"),
            "amount_micros": amount,
            "receipt_id": body.receipt_id,
            "reverses": body.reverses,
        },
        note=body.note,
    )
    session.add(
        GovernanceReceipt(
            month=report.month,
            receipt_id=body.receipt_id,
            reverses=body.reverses,
            event_id=event.id,
            amount_micros=amount,
            request_hash=request_hash,
        )
    )


def _cell(value: str) -> str:
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def export_csv(report: MonthlyGovernance, *, focus: bool = False) -> str:
    if report.stage not in {"approved", "posted"} or report.blockers:
        raise HTTPException(409, "仅可导出已复核且无异议的最新清单")
    assert report.invoice_yuan and report.reference and report.latest
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    if focus:
        # 仅按实际有依据的字段映射，内部唯一键和复核快照通过扩展列保留。
        start = date.fromisoformat(report.month + "-01")
        end = date(start.year + start.month // 12, start.month % 12 + 1, 1)
        writer.writerow(
            [
                "BillingPeriodStart",
                "BillingPeriodEnd",
                "SubAccountId",
                "SubAccountName",
                "ResourceId",
                "ResourceName",
                "ServiceName",
                "ProviderName",
                "BillingCurrency",
                "BilledCost",
                "EffectiveCost",
                "ConsumedQuantity",
                "ConsumedUnit",
                "x_ChannelId",
                "x_Invoice",
                "x_ApprovalId",
                "x_Revision",
            ]
        )
        sources = {(g.department_id, g.channel_id): g.lines for g in report.groups}
        for row, amount in zip(report.rows, report.allocated_yuan, strict=True):
            lines = sources[row.group]
            writer.writerow(
                [
                    start,
                    end,
                    _cell(row.department_id),
                    _cell(row.department),
                    _cell(row.project_id),
                    _cell(row.project),
                    _cell(row.model),
                    _cell(lines[0].supplier if lines else row.channel_id),
                    "CNY",
                    amount,
                    amount,
                    row.calls,
                    "Requests",
                    _cell(row.channel_id),
                    _cell(report.reference),
                    report.approval_id,
                    report.revision,
                ]
            )
        return buf.getvalue()
    writer.writerow(
        [
            "月份",
            "部门ID",
            "部门",
            "项目ID",
            "项目",
            "模型",
            "渠道",
            "调用次数",
            "网关成本(元)",
            "分摊金额(元)",
            "凭证",
            "分摊规则",
            "复核审计ID",
            "供应商",
            "合同版本",
            "币种",
            "凭证行号",
            "容差制度",
            "容差版本",
            "容差(基点)",
            "汇总截止",
            "明细版本",
            "过账回执",
        ]
    )
    by_group = {(g.department_id, g.channel_id): g.lines for g in report.groups}
    for row, amount in zip(report.rows, report.allocated_yuan, strict=True):
        lines = by_group[row.group]
        writer.writerow(
            [
                report.month,
                _cell(row.department_id),
                _cell(row.department),
                _cell(row.project_id),
                _cell(row.project),
                _cell(row.model),
                _cell(row.channel_id),
                row.calls,
                yuan(row.cost_micros),
                amount,
                _cell(report.reference),
                report.rule,
                report.approval_id,
                *(_cell(v) for v in (lines[0].basis if lines else ("", "", ""))),
                _cell(" / ".join(line.line_no for line in lines)),
                _cell(report.tolerance.reference),
                report.tolerance.version,
                report.tolerance.basis_points,
                report.cutoff.isoformat() if report.cutoff else "",
                report.detail_version,
                _cell(report.receipt_id or ""),
            ]
        )
    if report.shared_fee:
        for share in report.shares:
            writer.writerow(
                [
                    report.month,
                    _cell(share.department_id),
                    _cell(share.department),
                    "",
                    "",
                    "平台运营费",
                    "",
                    0,
                    "",
                    share.amount_yuan,
                    _cell(report.shared_fee.voucher),
                    "platform-" + report.shared_fee.basis,
                    report.approval_id,
                    "",
                    "",
                    "CNY",
                    "",
                    "",
                    "",
                    "",
                    report.cutoff.isoformat() if report.cutoff else "",
                    report.detail_version,
                    _cell(report.receipt_id or ""),
                ]
            )
    return buf.getvalue()
