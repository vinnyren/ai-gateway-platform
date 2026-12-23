"""内容留存 API：部门留存开关申请、调阅申请、读取已批准的调阅（方案 5.13）。"""

import uuid
from datetime import date
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from gw_contracts.content_archive import ContentArchiveError, content_key
from gw_contracts.events import ContentRecord
from portal_api import approvals, audit, content, content_package
from portal_api.api.access_audit import audit_refusals
from portal_api.api.deps import INTERNAL_CONTROL, ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.schemas import ApprovalOut
from portal_api.models import Approval, Department

router = APIRouter(prefix="/api/v1")


class Custody(BaseModel):
    configured: bool
    transit: bool
    protected_transport: bool
    external_keys: int
    local_keys: int
    destroyed: int
    purged: int


@router.get("/content-archive/custody", dependencies=INTERNAL_CONTROL)
async def custody(request: Request, session: SessionDep, principal: PrincipalDep) -> Custody:
    """只返回托管方式及匿名统计，不显示密钥标识、存储地址或用户。"""
    await require(request, session, principal, None, "content", "request_access")
    archive: content.ContentArchive | None = request.app.state.content
    cfg = request.app.state.settings
    cols = content_key.c
    active = cols.destroyed_at.is_(None)
    remote = cols.kek_id.startswith("transit/")
    counts = (
        await session.execute(
            select(
                func.count().filter(active & remote),
                func.count().filter(active & ~remote),
                func.count(cols.destroyed_at),
                func.count(cols.purged_at),
            )
        )
    ).one()
    return Custody(
        configured=archive is not None,
        transit=bool(archive and cfg.content_transit_url),
        protected_transport=cfg.s3_endpoint.startswith("https://")
        and (not cfg.content_transit_url or cfg.content_transit_url.startswith("https://")),
        external_keys=counts[0],
        local_keys=counts[1],
        destroyed=counts[2],
        purged=counts[3],
    )


class RetentionRequestIn(BaseModel):
    retain: bool
    sample_percent: int | None = Field(None, ge=1, le=100, strict=True)
    reason: str = Field(min_length=1, max_length=2000)


class AccessRequestIn(BaseModel):
    department_id: uuid.UUID
    day: date = Field(description="调用结束时刻的 UTC 日期")
    call_id: str = Field(min_length=1, max_length=50, pattern=r"^[A-Za-z0-9._-]+$")
    purpose: content.AccessPurpose
    allow_export: bool = False
    reason: str = Field(min_length=1, max_length=2000)


def _http(exc: approvals.ApprovalError | content.ContentAccessError) -> HTTPException:
    return HTTPException(exc.code, str(exc))


@router.post(
    "/departments/{department_id}/content-retention-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[*INTERNAL_CONTROL, Depends(audit_refusals)],
)
async def request_retention_change(
    department_id: uuid.UUID,
    body: RetentionRequestIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    if await session.get(Department, department_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    kind = content.DEPARTMENT_CONTENT_RETENTION
    await require(request, session, principal, department_id, *kind.submit_permission)
    try:
        approval = await approvals.submit(
            session,
            actor,
            kind,
            str(department_id),
            content.RetentionChange(retain=body.retain, sample_percent=body.sample_percent),
            body.reason,
        )
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
    await session.commit()
    return approval


@router.post(
    "/content-access-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[*INTERNAL_CONTROL, Depends(audit_refusals)],
)
async def request_content_access(
    body: AccessRequestIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    kind = content.CONTENT_ACCESS
    await require(request, session, principal, body.department_id, *kind.submit_permission)
    ref = content.ContentRef(body.department_id, body.day, body.call_id)
    try:
        approval = await approvals.submit(
            session,
            actor,
            kind,
            str(ref),
            content.AccessRequest(purpose=body.purpose, allow_export=body.allow_export),
            body.reason,
        )
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
    await session.commit()
    return approval


@router.get(
    "/content-access/{approval_id}", dependencies=[*INTERNAL_CONTROL, Depends(audit_refusals)]
)
async def read_content(
    approval_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> dict[str, Any]:
    archive: content.ContentArchive | None = request.app.state.content
    if archive is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "content archive not configured")
    approval = await session.get(Approval, approval_id)
    if approval is None or approval.type != content.CONTENT_ACCESS.type:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "content access approval not found")
    await require(
        request,
        session,
        principal,
        approval.department_id,
        *content.CONTENT_ACCESS.submit_permission,
    )
    try:
        record = await content.read_granted(session, archive, actor, approval_id)
    except content.ContentAccessError as exc:
        raise _http(exc) from exc
    except (
        BotoCoreError,
        ClientError,
        ContentArchiveError,
        InvalidTag,
        OSError,
        ValueError,
    ) as exc:
        raise HTTPException(503, "内容对象读取或完整性核验失败") from exc
    return record.model_dump(mode="json")


@router.post(
    "/content-access/{approval_id}/evidence",
    dependencies=[*INTERNAL_CONTROL, Depends(audit_refusals)],
)
async def export_evidence(
    approval_id: uuid.UUID,
    request: Request,
    response: Response,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> content_package.EvidenceFile:
    approval = await session.get(Approval, approval_id)
    if (
        not approval
        or approval.type != content.CONTENT_ACCESS.type
        or approval.payload.get("allow_export") is not True
        or approval.maker != actor.subject
    ):
        raise HTTPException(403, "仅可导出本人获批的取证申请")
    data = await read_content(approval_id, request, session, principal, actor)
    package = content_package.build(approval, ContentRecord.model_validate(data))
    await audit.append(
        session,
        actor,
        "content.export",
        "approval",
        str(approval_id),
        after={"sha256": package.sha256, "department_id": str(approval.department_id)},
    )
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return package


class SampleRequest(content.OrgSample):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


@router.post("/customer-orgs/{org_id}/sampling", response_model=ApprovalOut, status_code=201)
async def sample_request(
    org_id: uuid.UUID,
    body: SampleRequest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    kind = content.ORG_SAMPLE
    await require(request, session, principal, None, *kind.submit_permission)
    await require(request, session, principal, None, "customer_org", "read")
    try:
        decision = await approvals.submit(
            session,
            actor,
            kind,
            str(org_id),
            content.OrgSample.model_validate(body.model_dump(exclude={"reason"})),
            body.reason,
        )
    except approvals.ApprovalError as exc:
        raise _http(exc) from exc
    await session.commit()
    return decision
