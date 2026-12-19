"""合规确认单与实名核验 API（方案 5.10、7.1、13.2）。"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import select

from portal_api import compliance, customer, kyc
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import (
    ChecklistItemOut,
    ChecklistOut,
    KycDecisionIn,
    KycRevealOut,
    KycStatusOut,
    KycSubmissionOut,
    KycSubmitIn,
    NoteIn,
    RevokeOut,
    SignoffIn,
)
from portal_api.models import KycSubmission, KycSubmissionStatus

router = APIRouter(prefix="/api/v1")


def _retention_months(request: Request) -> int:
    months: int = request.app.state.settings.content_retention_months
    return months


# ---- 合规确认单 ----


@router.get("/compliance/checklist", response_model=ChecklistOut)
async def get_checklist(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> ChecklistOut:
    await require(request, session, principal, None, "onboarding", "read")
    rows = await compliance.signoffs(session)
    months = _retention_months(request)
    state = compliance.readiness(rows, months)
    items = []
    for item in compliance.ITEMS:
        row = rows.get(item.key)
        items.append(
            ChecklistItemOut(
                key=item.key,
                title=item.title,
                reference_hint=item.reference_hint,
                numeric=item.numeric,
                signed=row is not None,
                reference=row.reference if row else None,
                value=row.value if row else None,
                note=row.note if row else None,
                signed_by=row.signed_by if row else None,
                signed_at=row.signed_at if row else None,
                expires_at=row.expires_at if row else None,
            )
        )
    return ChecklistOut(
        items=items,
        ready=state.ready,
        missing=list(state.missing),
        retention_mismatch=state.retention_mismatch,
        retention_months=months,
        onboarding_enabled=await customer.onboarding_enabled(session, months),
    )


@router.put("/compliance/checklist/{item}", response_model=ChecklistOut)
async def sign_item(
    item: str,
    body: SignoffIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ChecklistOut:
    await require(request, session, principal, None, "onboarding", "manage")
    await compliance.sign(
        session,
        actor,
        item,
        body.reference,
        body.value,
        body.note,
        _retention_months(request),
        body.expires_at,
    )
    await session.commit()
    return await get_checklist(request, session, principal)


@router.post("/compliance/checklist/{item}/revoke", response_model=RevokeOut)
async def revoke_item(
    item: str,
    body: NoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> RevokeOut:
    """撤销签字；开户开关若开着会同时关闭。"""
    await require(request, session, principal, None, "onboarding", "manage")
    closed = await compliance.revoke(session, actor, item, body.note)
    await session.commit()
    return RevokeOut(onboarding_closed=closed)


# ---- 实名 ----


def _vault(request: Request) -> kyc.Vault:
    vault: kyc.Vault | None = request.app.state.kyc_vault
    if vault is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "real-name verification is not configured"
        )
    return vault


@router.get("/customer-orgs/{org_id}/kyc", response_model=KycStatusOut)
async def kyc_status(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> KycStatusOut:
    await require_org(request, session, principal, org_id, "kyc", "read_own")
    org = await customer.load_org(session, org_id)
    latest = await session.scalar(
        select(KycSubmission)
        .where(KycSubmission.customer_org_id == org_id)
        .order_by(KycSubmission.created_at.desc(), KycSubmission.id.desc())
        .limit(1)
    )
    return KycStatusOut(
        kyc_status=org.kyc_status.value,
        accepting=request.app.state.kyc_vault is not None,
        latest=KycSubmissionOut.model_validate(latest) if latest else None,
    )


@router.post(
    "/customer-orgs/{org_id}/kyc",
    response_model=KycSubmissionOut,
    status_code=status.HTTP_201_CREATED,
)
async def submit_kyc(
    org_id: uuid.UUID,
    body: KycSubmitIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> KycSubmission:
    """组织管理员提交实名。有核验接口时同步返回结果，否则为「待审核」。"""
    await require_org(request, session, principal, org_id, "kyc", "submit")
    vault = _vault(request)
    subject = kyc.parse_subject(body.subject_type, body.name, body.id_number, body.legal_rep_name)
    settings = request.app.state.settings
    row = await kyc.submit(
        session,
        vault,
        request.app.state.kyc_verifier,
        actor,
        org_id,
        subject,
        daily_limit=settings.kyc_daily_attempts,
        timeout_s=settings.kyc_timeout_s,
    )
    await session.commit()
    return row


@router.get("/kyc-submissions", response_model=list[KycSubmissionOut])
async def list_submissions(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    status_: Annotated[
        Literal["pending", "verified", "rejected"] | None, Query(alias="status")
    ] = None,
    customer_org_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[KycSubmission]:
    await require(request, session, principal, None, "kyc", "read")
    query = select(KycSubmission).order_by(KycSubmission.created_at.desc(), KycSubmission.id.desc())
    if status_ is not None:
        query = query.where(KycSubmission.status == KycSubmissionStatus(status_))
    if customer_org_id is not None:
        query = query.where(KycSubmission.customer_org_id == customer_org_id)
    return list((await session.scalars(query.limit(limit))).all())


@router.post("/kyc-submissions/{submission_id}/decision", response_model=KycSubmissionOut)
async def decide_submission(
    submission_id: uuid.UUID,
    body: KycDecisionIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> KycSubmission:
    """合规人工审核待审核的提交（核验接口未接入或故障时）。"""
    await require(request, session, principal, None, "kyc", "review")
    row = await kyc.decide(session, actor, submission_id, body.approve, body.reason, body.note)
    await session.commit()
    return row


@router.post("/kyc-submissions/{submission_id}/reveal", response_model=KycRevealOut)
async def reveal_submission(
    submission_id: uuid.UUID,
    body: NoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> KycRevealOut:
    """解密证件号，须写明事由，入审计。"""
    await require(request, session, principal, None, "kyc", "reveal")
    row, number = await kyc.reveal(session, _vault(request), actor, submission_id, body.note)
    await session.commit()
    return KycRevealOut(id=row.id, id_number=number)
