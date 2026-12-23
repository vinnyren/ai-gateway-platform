"""全局内控治理。读、提交、复核与导出都留痕；读事件和导出事件不参与业务状态计算。"""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from gw_contracts import retention_hold
from portal_api import (
    audit,
    compliance,
    governance,
    retention_capture,
    retention_evidence,
    retention_matrix,
    retention_review,
)
from portal_api.api.access_audit import audit_refusals
from portal_api.api.deps import (
    INTERNAL_CONTROL,
    ActorDep,
    PrincipalDep,
    SessionDep,
    require,
)
from portal_api.auth import STAFF_REALM
from portal_api.governance import CostDecisionIn, InvoiceIn, MonthlyGovernance, ReviewIn
from portal_api.retention_review import RetentionReview


async def _read(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "governance", "read")


async def _manage(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    await require(request, session, principal, None, "governance", "manage")


router = APIRouter(
    prefix="/api/v1/governance",
    dependencies=[*INTERNAL_CONTROL, Depends(audit_refusals), Depends(_read)],
)
Month = Annotated[str, Path(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")]


async def _report(request: Request, session: SessionDep, month: Month) -> MonthlyGovernance:
    return await governance.monthly(
        session, request.app.state.clickhouse, month, request.app.state.settings.report_timezone
    )


@router.get("/months/{month}")
async def governance_month(
    request: Request, session: SessionDep, actor: ActorDep, month: Month
) -> MonthlyGovernance:
    report = await _report(request, session, month)
    await audit.append(
        session,
        actor,
        "governance.month_read",
        "governance_access",
        month,
        after={"rows": len(report.rows), "revision": report.revision},
    )
    await session.commit()
    return report


@router.post("/months/{month}/fee-preview", dependencies=[Depends(_manage)])
async def preview_shared_fee(
    request: Request, session: SessionDep, month: Month, body: governance.FeePreview
) -> list[governance.FeeShare]:
    """使用相同的归属明细和尾差算法。不写入账单、分录或审批。"""
    report = await _report(request, session, month)
    if body.revision != report.revision:
        raise HTTPException(409, "用量或分摊依据已更新，请刷新后重试")
    if report.missing_calls or report.unknown_calls:
        raise HTTPException(409, "成本明细不完整，暂不能试算")
    return governance.distribute(body, report.rows)


@router.post("/months/{month}/invoice", status_code=204, dependencies=[Depends(_manage)])
async def submit_invoice(
    request: Request, session: SessionDep, actor: ActorDep, month: Month, body: InvoiceIn
) -> None:
    await governance.lock(session, month)
    await governance.record(session, actor, await _report(request, session, month), body)
    await session.commit()


@router.post("/months/{month}/decision", status_code=204, dependencies=[Depends(_manage)])
async def decide_allocation(
    request: Request, session: SessionDep, actor: ActorDep, month: Month, body: CostDecisionIn
) -> None:
    await governance.lock(session, month)
    await governance.record(session, actor, await _report(request, session, month), body)
    await session.commit()


@router.get("/months/{month}/allocation.csv", response_class=Response)
async def allocation_csv(
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    month: Month,
    revision: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
    layout: Literal["local", "focus"] = "local",
) -> Response:
    await governance.lock(session, month)
    report = await _report(request, session, month)
    governance.check_revision(revision, report.revision)
    content = governance.export_csv(report, focus=layout == "focus")
    await audit.append(
        session,
        actor,
        "governance.export",
        "governance_access",
        month,
        after={
            "revision": revision,
            "rows": len(report.rows),
            "layout": layout,
            "file_sha256": hashlib.sha256(content.encode()).hexdigest(),
        },
    )
    await session.commit()
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="allocation-{month}.csv"',
            "Cache-Control": "no-store",
        },
    )


async def _retention(request: Request, session: SessionDep) -> RetentionReview:
    state = request.app.state
    return await retention_review.status(
        session,
        state.settings,
        state.content is not None,
        state.anchors.retention_days if state.anchors is not None else None,
    )


@router.get("/retention")
async def retention_policy(
    request: Request, session: SessionDep, actor: ActorDep
) -> RetentionReview:
    review = await _retention(request, session)
    await audit.append(
        session,
        actor,
        "governance.retention_read",
        "governance_access",
        "policy",
        after={"revision": review.revision},
    )
    await session.commit()
    return review


@router.post("/retention/review", status_code=204, dependencies=[Depends(_manage)])
async def review_retention(
    request: Request, session: SessionDep, actor: ActorDep, body: ReviewIn
) -> None:
    await compliance.lock_onboarding(session, shared=True)
    await governance.lock(session, "policy")
    await retention_review.attest(session, actor, await _retention(request, session), body)
    await session.commit()


@router.post("/months/{month}/tolerance", status_code=204, dependencies=[Depends(_manage)])
async def set_month_tolerance(
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    month: Month,
    body: governance.ToleranceIn,
) -> None:
    await governance.lock(session, month)
    await governance.set_tolerance(session, actor, await _report(request, session, month), body)
    await session.commit()


@router.post("/months/{month}/receipt", status_code=204, dependencies=[Depends(_manage)])
async def acknowledge_receipt(
    request: Request, session: SessionDep, actor: ActorDep, month: Month, body: governance.ReceiptIn
) -> None:
    await governance.lock(session, month)
    await governance.acknowledge(session, actor, await _report(request, session, month), body)
    await session.commit()


@router.post("/retention/inspect", status_code=204, dependencies=[Depends(_manage)])
async def inspect_retention(
    request: Request, session: SessionDep, actor: ActorDep, body: ReviewIn
) -> None:
    review = await _retention(request, session)
    governance.check_revision(body.revision, review.revision)
    state = request.app.state
    try:
        async with asyncio.timeout(45):
            result = await retention_evidence.collect(
                session, state.settings, state.clickhouse, review.basis
            )
    except TimeoutError:
        now = datetime.now(UTC)
        result = retention_evidence.Inspection(
            basis=review.basis,
            checked_at=now,
            valid_until=now + timedelta(hours=review.policy.evidence_hours),
            checks=[
                retention_evidence.Check(
                    label="存储核验", state="failed", detail="抽检超时，请核实服务状态后重试"
                )
            ],
        )
    await governance.lock(session, "policy")
    governance.check_revision(body.revision, (await _retention(request, session)).revision)
    await audit.append(
        session,
        actor,
        "governance.retention_inspect",
        governance.RETENTION,
        "inspection",
        after=result.model_dump(mode="json"),
        note=body.note,
    )
    await session.commit()


@router.post("/retention/holds", status_code=204, dependencies=[Depends(_manage)])
async def create_hold(
    request: Request, session: SessionDep, actor: ActorDep, body: retention_review.HoldIn
) -> None:
    await retention_hold.lock(session, write=True)
    await governance.lock(session, "policy")
    await retention_review.freeze(session, actor, await _retention(request, session), body)
    await session.commit()


@router.post("/retention/holds/{hold_id}/release", status_code=204, dependencies=[Depends(_manage)])
async def release_hold(
    request: Request, session: SessionDep, actor: ActorDep, hold_id: int, body: ReviewIn
) -> None:
    await retention_hold.lock(session, write=True)
    await governance.lock(session, "policy")
    await retention_review.release(
        session, actor, await _retention(request, session), hold_id, body
    )
    await session.commit()


@router.get("/retention/evidence.json", response_class=Response)
async def export_retention(
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    revision: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
) -> Response:
    review = await _retention(request, session)
    governance.check_revision(revision, review.revision)
    data = review.model_dump_json().encode()
    await audit.append(
        session,
        actor,
        "governance.retention_export",
        "governance_access",
        "policy",
        after={
            "revision": revision,
            "file_sha256": hashlib.sha256(data).hexdigest(),
            "inspection_id": review.inspected_by.id if review.inspected_by else None,
        },
    )
    await session.commit()
    return Response(
        data,
        media_type="application/json",
        headers={
            "Content-Disposition": 'attachment; filename="retention-evidence.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/retention/holds/{hold_id}/capture", status_code=204, dependencies=[Depends(_manage)])
async def capture_hold(
    request: Request, session: SessionDep, actor: ActorDep, hold_id: int, body: ReviewIn
) -> None:
    review = await _retention(request, session)
    governance.check_revision(body.revision, review.revision)
    hold = next((h for h in review.holds if h.id == hold_id), None)
    if hold is None:
        raise HTTPException(409, "保全已解除或不存在")
    snapshots = await retention_capture.capture(request.app.state.clickhouse, hold)
    await governance.lock(session, "policy")
    governance.check_revision(body.revision, (await _retention(request, session)).revision)
    await retention_capture.save(session, actor, hold, snapshots, body.note)
    await session.commit()


@router.get("/retention/matrix")
async def retention_schedule(request: Request, session: SessionDep) -> retention_matrix.Matrix:
    return await retention_matrix.matrix(session, request.app.state.settings)


@router.post("/retention/matrix", status_code=204, dependencies=[Depends(_manage)])
async def schedule_change(
    request: Request, session: SessionDep, actor: ActorDep, body: retention_matrix.PeriodChange
) -> None:
    await retention_matrix.change(session, actor, request.app.state.settings, body)


@router.get("/retention/evidence.csv")
async def control_evidence(
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    template: Annotated[str, Query(pattern="^(regulator|mlps|iso)$")],
) -> Response:
    """内部取证底表。所含范围严格限定于门户，不包含正文或个人信息。"""
    import csv
    import io

    state = await retention_matrix.matrix(session, request.app.state.settings)
    review = await _retention(request, session)
    title, keys = {
        "regulator": ("监管报送底表", set(retention_matrix.SOURCES)),
        "mlps": ("等保核查清单", {"usage", "audit", "review", "metrics", "config"}),
        "iso": ("ISO 27001 取证", {"config", "metrics", "audit", "billing"}),
    }[template]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "材料",
            "统计时间",
            "数据类型",
            "期限",
            "单位",
            "到期条数",
            "最早到期记录",
            "处置约束",
            "有效保全",
            "存储抽检",
            "策略版本",
            "复核快照",
        ]
    )
    for item in state.rows:
        if item.key in keys:
            writer.writerow(
                [
                    title,
                    state.as_of.isoformat(),
                    item.name,
                    state.active.model_dump()[item.key],
                    item.unit,
                    item.due,
                    item.first.isoformat() if item.first else "",
                    item.action,
                    len(review.holds),
                    review.evidence_state,
                    state.revision,
                    review.revision,
                ]
            )
    data = buf.getvalue().encode("utf-8-sig")
    await audit.append(
        session,
        actor,
        "retention.controls_export",
        "governance_access",
        template,
        after={"sha256": hashlib.sha256(data).hexdigest(), "revision": state.revision},
    )
    await session.commit()
    return Response(
        data,
        media_type="text/csv",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="controls-{template}.csv"',
        },
    )
