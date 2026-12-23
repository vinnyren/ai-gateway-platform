"""分摊精度、归属质量、复核隔离、异议和过期保护。"""

import csv
import io
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from portal_api import governance as g
from portal_api.api.governance_routes import router
from portal_api.invoice import InvoiceLine
from portal_api.models import AuditLog
from portal_api.settings import Settings


def _row(cost: int, **overrides: object) -> g.AllocationRow:
    return g.AllocationRow.model_validate(
        {
            "department_id": "d1",
            "department": "开发",
            "project_id": "p1",
            "project": "=1+1",
            "channel_id": "c",
            "model": "m",
            "calls": 1,
            "cost_micros": cost,
            "missing_calls": 0,
            "unknown_calls": 0,
            "issue": None,
        }
        | overrides
    )


def _report(
    rows: list[g.AllocationRow],
    event: g.Reconciliation | None = None,
    closed: bool = True,
) -> g.MonthlyGovernance:
    log = (
        AuditLog(
            id=1, actor="a", occurred_at=datetime.now(UTC), note="依据", after=event.model_dump()
        )
        if event
        else None
    )
    return g.summarize("2025-01", "Asia/Shanghai", rows, None, closed, log)


def _invoice(report: g.MonthlyGovernance) -> g.Reconciliation:
    body = g.InvoiceIn(
        reference=" ref ", amount_yuan="1.000000", revision=report.revision, note="已核对"
    )
    return g.transition(report, body, "a")


def _approve(report: g.MonthlyGovernance, actor: str = "b") -> g.Reconciliation:
    return g.transition(
        report,
        g.CostDecisionIn(revision=report.revision, note="非本人提交", decision="approve"),
        actor,
    )


@given(st.lists(st.integers(1, 10**12), min_size=1, max_size=40), st.integers(1, 10**15))
def test_exact_allocation(costs: list[int], invoice: int) -> None:
    shares = g.allocate(costs, invoice)
    assert sum(shares) == invoice
    for share, cost in zip(shares, costs, strict=True):
        assert abs(share * sum(costs) - invoice * cost) < sum(costs)


@pytest.mark.parametrize("value", ["0", "-1", "0.0000001", "NaN", "1e10", ""])
def test_invalid_invoice(value: str) -> None:
    with pytest.raises(ValidationError):
        g.InvoiceIn(reference="a", amount_yuan=value, revision="a" * 64, note="核对")


@pytest.mark.parametrize(
    ("row", "closed"),
    [
        (_row(995_000), True),  # 恰好 0.5%
        (_row(1_005_000), True),
        (_row(1_000_000, issue="未标记项目"), True),
        (_row(1_000_000, missing_calls=1), True),
        (_row(1_000_000, unknown_calls=1), True),
        (_row(1_000_000), False),
        (_row(0), True),
    ],
)
def test_blockers_prevent_approval(row: g.AllocationRow, closed: bool) -> None:
    submitted = _report([row], _invoice(_report([row])), closed)
    assert submitted.blockers and not submitted.allocated_yuan
    with pytest.raises(HTTPException) as exc:
        _approve(submitted)
    assert exc.value.status_code == 409


def test_dual_control_disputes_export_and_drift() -> None:
    rows = [_row(500_000), _row(495_001, project_id="p2")]
    submitted = _report(rows, _invoice(_report(rows)))
    assert not submitted.blockers
    with pytest.raises(HTTPException) as exc:
        _approve(submitted, "a")
    assert exc.value.status_code == 403
    decision = _approve(submitted)
    approved = _report(rows, decision)
    data = list(csv.reader(io.StringIO(g.export_csv(approved))))
    assert data[1][4] == "'=1+1"
    assert sum(Decimal(row[9]) for row in data[1:]) == 1
    dispute = g.transition(
        approved, g.CostDecisionIn(revision=approved.revision, decision="dispute", note="异议"), "a"
    )
    disputed = _report(rows, dispute)
    changed = _report([_row(500_000, project_id="p3"), rows[1]], decision)
    assert changed.stage == "stale"
    assert disputed.stage == "disputed"
    for report in (submitted, disputed, changed):
        with pytest.raises(HTTPException):
            g.export_csv(report)
    with pytest.raises(HTTPException):
        _approve(disputed)
    with pytest.raises(HTTPException):
        _invoice(approved)
    with pytest.raises(HTTPException):
        g.check_revision(approved.revision, changed.revision)


def test_whitelabel_hidden_even_without_credentials() -> None:
    app = FastAPI()
    app.include_router(router)
    app.state.settings = Settings(internal_control_enabled=False)
    client = TestClient(app)
    for method, path in [
        ("GET", "months/2025-01"),
        ("GET", "months/2025-01/allocation.csv"),
        ("POST", "months/2025-01/invoice"),
        ("POST", "months/2025-01/decision"),
        ("POST", "months/2025-01/tolerance"),
        ("POST", "months/2025-01/receipt"),
        ("GET", "retention"),
        ("POST", "retention/review"),
        ("POST", "retention/inspect"),
        ("GET", "retention/evidence.json"),
        ("POST", "retention/holds"),
        ("POST", "retention/holds/1/release"),
        ("POST", "retention/holds/1/capture"),
    ]:
        assert client.request(method, "/api/v1/governance/" + path, json={}).status_code == 404


def _line(dept: str, channel: str, amount: str, **overrides: str) -> InvoiceLine:
    return InvoiceLine.model_validate(
        {
            "department_id": dept,
            "channel_id": channel,
            "supplier": channel,
            "contract_version": "2025-01",
            "line_no": "L1",
            "currency": "CNY",
            "original": amount,
            "deduction": "0",
            "fx_rate": "1",
            "adjustment_reason": "",
        }
        | overrides
    )


def test_equal_totals_cannot_hide_group_differences() -> None:
    rows = [_row(60_000_000), _row(40_000_000, department_id="d2", channel_id="b")]
    base = _report(rows)
    with pytest.raises(HTTPException) as exc:
        _invoice(base)
    assert exc.value.status_code == 409
    body = g.InvoiceIn(
        reference="A+B",
        revision=base.revision,
        note="核算",
        lines=[_line("d1", "c", "50"), _line("d2", "b", "50")],
    )
    pending = _report(rows, g.transition(base, body, "a"))
    assert pending.difference_yuan == "0.000000"
    assert [i.difference_yuan for i in pending.groups] == ["10.000000", "-10.000000"]
    assert len(pending.blockers) == 2 and not pending.allocated_yuan
    with pytest.raises(HTTPException):
        _approve(pending)


def test_exact_group_split_and_foreign_currency() -> None:
    rows = [_row(25_000_000), _row(25_000_000, project_id="p2"), _row(50_000_000, channel_id="b")]
    report = _report(rows)
    lines = [
        _line(
            "d1", "c", "11", currency="USD", fx_rate="5.01", deduction="1", adjustment_reason="返利"
        ),
        _line("d1", "b", "49"),
        _line("d1", "b", "0.9", line_no="L2"),
    ]
    valid = g.InvoiceIn(reference="INV", revision=report.revision, note="核算", lines=lines)
    result = _report(rows, g.transition(report, valid, "maker"))
    assert result.allocated_yuan == ["25.050000", "25.050000", "49.900000"]
    assert _line("d", "c", "0.000001", currency="USD", fx_rate="7.5").micros == 8
    for invalid in (lines[:1], [*lines, _line("d2", "c", "1", line_no="extra")]):
        with pytest.raises(HTTPException):
            g.transition(report, valid.model_copy(update={"lines": invalid}), "maker")
    for invalid in (lines * 2, [*lines, _line("d1", "c", "1", contract_version="v2")]):
        with pytest.raises(ValidationError):
            g.InvoiceIn(reference="inv", revision=report.revision, note="核算", lines=invalid)


@pytest.mark.parametrize(
    "changes",
    [
        {"fx_rate": "2"},
        {"fx_rate": "0", "currency": "USD"},
        {"deduction": "1"},
        {"deduction": "3", "adjustment_reason": "超额"},
        {"original": "1e6"},
        {"original": "999999999999", "fx_rate": "999999", "currency": "USD"},
    ],
)
def test_invalid_line(changes: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        _line("d", "c", "2", **changes)


@pytest.mark.parametrize(
    ("basis", "weights", "expected"),
    [
        ("equal", {}, ["0.000003", "0.000002"]),
        ("fixed", {"d1": 8000, "d2": 2000}, ["0.000004", "0.000001"]),
        ("usage", {}, ["0.000001", "0.000004"]),
    ],
)
def test_shared_fee_tail(basis: str, weights: dict[str, int], expected: list[str]) -> None:
    rows = [_row(8, department_id="d2"), _row(1), _row(1)]
    fee = g.SharedFee.model_validate(
        dict(amount="0.000005", voucher="op", basis=basis, bps=weights)
    )
    preview = g.FeePreview.model_validate(
        {**fee.model_dump(exclude={"voucher"}), "revision": "a" * 64}
    )
    assert g.distribute(preview, rows) == g.distribute(fee, rows)
    with pytest.raises(ValidationError):
        g.FeePreview.model_validate({**fee.model_dump(), "revision": "a" * 64})
    assert [s.amount_yuan for s in g.distribute(fee, rows)] == expected
    if weights:
        with pytest.raises(HTTPException):
            g.distribute(fee, rows[1:])
    with pytest.raises(ValidationError):
        g.SharedFee.model_validate(dict(amount="1", voucher="op", basis="fixed", bps={"d1": 9999}))


def test_only_department_preview_accepts_unassigned_project() -> None:
    fee = g.SharedFee.model_validate(dict(amount="1", voucher="op", basis="equal"))
    preview = g.FeePreview.model_validate(dict(amount="1", basis="equal", revision="a" * 64))
    known = _row(5).model_copy(update={"project_id": "", "issue": "未标记项目"})
    assert len(g.distribute(preview, [known])) == 1
    with pytest.raises(HTTPException):
        g.distribute(fee, [known])
    for changes in (
        {"issue": "部门不存在"},
        {"issue": "项目不存在或跨部门"},
        {"missing_calls": 1},
        {"unknown_calls": 1},
    ):
        with pytest.raises(HTTPException):
            g.distribute(preview, [known.model_copy(update=changes)])
