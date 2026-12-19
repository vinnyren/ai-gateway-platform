"""全局内控治理。读、提交、复核与导出都留痕；读事件和导出事件不参与业务状态计算。"""

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from portal_api import audit, compliance, governance, retention_review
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


router = APIRouter(prefix="/api/v1/governance", dependencies=[*INTERNAL_CONTROL, Depends(_read)])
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
) -> Response:
    await governance.lock(session, month)
    report = await _report(request, session, month)
    governance.check_revision(revision, report.revision)
    content = governance.export_csv(report)
    await audit.append(
        session,
        actor,
        "governance.export",
        "governance_access",
        month,
        after={
            "revision": revision,
            "rows": len(report.rows),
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
