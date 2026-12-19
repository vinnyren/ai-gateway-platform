"""内控月度分摊。只生成内部成本清单，不操作客户账本和预算。

状态来自最新的治理审计事件。查询、复核和导出始终按同一规则重算，重新汇总时间不影响
指纹。金额、归属、模型或渠道变化使原复核失效，异议和重新提交保留历史。
"""

import csv
import hashlib
import io
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from gw_domain.money import MICRO_PER_YUAN
from portal_api import audit
from portal_api.cost_report import yuan
from portal_api.models import AuditLog, Department, Project

RULE = "usage-proportional-v1"
MONTHLY = "governance_month"
RETENTION = "governance_retention"
# 月份的参数均由路由校验。只读部门用量，同成本报表的日汇总及报表时区。
_SQL = """
SELECT principal_id, project_id, model, channel_id, sum(calls) AS total_calls,
       sum(cost_missing_calls) AS missing_calls,
       sumIf(calls, isNull(cost_missing_calls)) AS unknown_calls,
       sum(cost_micros) AS amount, toString(max(computed_at)) AS last_update
FROM usage_daily FINAL
WHERE principal_kind = 'department' AND day >= {start:Date} AND day < {end:Date}
GROUP BY principal_id, project_id, model, channel_id
ORDER BY principal_id, project_id, model, channel_id
"""


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    note: str = Field(min_length=1, max_length=2000)


class InvoiceIn(ReviewIn):
    reference: str = Field(min_length=1, max_length=200)
    amount_yuan: str = Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,6})?$")

    @field_validator("amount_yuan")
    @classmethod
    def positive(cls, value: str) -> str:
        if Decimal(value) <= 0:
            raise ValueError("供应商总额须大于零")
        return value


class CostDecisionIn(ReviewIn):
    decision: Literal["approve", "dispute"]


class Evidence(BaseModel):
    id: int
    actor: str
    occurred_at: datetime
    note: str | None


class AllocationRow(BaseModel):
    department_id: str
    department: str
    project_id: str
    project: str
    model: str
    channel_id: str
    calls: int
    cost_micros: int
    missing_calls: int
    unknown_calls: int
    issue: str | None


class Reconciliation(BaseModel):
    reference: str
    invoice_micros: int
    submitted_by: str
    fingerprint: str
    stage: Literal["submitted", "disputed", "approved"]


class MonthlyGovernance(BaseModel):
    month: str
    timezone: str
    rule: str
    computed_at: datetime | None
    revision: str
    fingerprint: str
    stage: Literal["showback", "submitted", "disputed", "approved", "stale"]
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
) -> MonthlyGovernance:
    fingerprint = digest([RULE, month, timezone, [r.model_dump() for r in rows]])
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
    if stale:
        blockers.append("用量或归属已变化，请重新提交对账")
    if not invoice:
        blockers.append("待录入同口径的供应商总额")
    elif abs(total - invoice) * 200 >= invoice:
        blockers.append("绝对差异率须小于 0.5%")
    if rec and rec.stage == "disputed":
        blockers.append("存在异议，请核查后重新提交对账")
    allocated = (
        [yuan(v) for v in allocate([r.cost_micros for r in rows], invoice)]
        if not blockers and invoice
        else []
    )
    return MonthlyGovernance(
        allocated_yuan=allocated,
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
        end <= datetime.now(ZoneInfo(timezone)).date(),
        await latest_event(session, MONTHLY, month),
    )


def transition(
    report: MonthlyGovernance, body: InvoiceIn | CostDecisionIn, actor: str
) -> Reconciliation:
    check_revision(body.revision, report.revision)
    if isinstance(body, InvoiceIn):
        if report.stage == "approved":
            raise HTTPException(409, "已复核的清单须先登记异议")
        return Reconciliation(
            reference=body.reference,
            invoice_micros=int(Decimal(body.amount_yuan) * MICRO_PER_YUAN),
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
        reference=report.reference,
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
    await audit.append(
        session,
        actor,
        f"governance.{rec.stage}",
        MONTHLY,
        report.month,
        before={"event_id": report.latest.id if report.latest else None, "stage": report.stage},
        after=rec.model_dump()
        | {
            "total_yuan": report.total_yuan,
            "isolated_yuan": report.isolated_yuan,
            "missing_calls": report.missing_calls,
            "unknown_calls": report.unknown_calls,
            "rule": report.rule,
            "timezone": report.timezone,
            "rows": len(report.rows),
        },
        note=body.note,
    )


def allocate(costs: list[int], invoice: int) -> list[int]:
    """按成本比例分摊，微元尾差按最大余数补齐，同余数沿用维度排序。"""
    total = sum(costs)
    if total <= 0 or invoice <= 0 or any(c < 0 for c in costs):
        raise ValueError("分摊依据无效")
    shares = [divmod(c * invoice, total) for c in costs]
    amounts = [whole for whole, _ in shares]
    ordered = sorted(range(len(costs)), key=lambda i: shares[i][1], reverse=True)
    for index in ordered[: invoice - sum(amounts)]:
        amounts[index] += 1
    return amounts


def _cell(value: str) -> str:
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def export_csv(report: MonthlyGovernance) -> str:
    if report.stage != "approved" or report.blockers:
        raise HTTPException(409, "仅可导出已复核且无异议的最新清单")
    assert report.invoice_yuan and report.reference and report.latest
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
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
        ]
    )
    for row, amount in zip(report.rows, report.allocated_yuan, strict=True):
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
                report.latest.id,
            ]
        )
    return buf.getvalue()
