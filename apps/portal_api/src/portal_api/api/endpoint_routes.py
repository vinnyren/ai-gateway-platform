"""Two-person activation of HTTPS services for real requests."""

import re
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from gw_domain.catalog import ComplianceLevel
from portal_api import audit, personal_endpoint
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.gateway_routes import access
from portal_api.models import Channel, ChannelStatus
from portal_api.service_endpoints import BOUND, Kind, require_scope

router = APIRouter(prefix="/api/v1/gateway/endpoints")


class EndpointRequest(BaseModel, extra="forbid", str_strip_whitespace=True):
    kind: Kind
    name: str = Field(default="", max_length=60)
    channel_id: UUID | None = None
    url: str = Field(max_length=500)
    note: str = Field(min_length=2, max_length=200)


class EndpointDecision(BaseModel, extra="forbid", str_strip_whitespace=True):
    action: Literal["activate", "reject", "revoke"]
    note: str = Field(min_length=2, max_length=200)


class EndpointRecord(BaseModel):
    id: UUID
    kind: Kind
    name: str
    channel_id: UUID | None
    url: str
    state: Literal["pending", "active", "rejected", "revoked"]
    note: str
    created_at: datetime
    reviewed_at: datetime | None
    decision_note: str | None
    mine: bool


async def _validate(
    body: EndpointRequest, request: Request, db: SessionDep, principal: PrincipalDep
) -> str:
    try:
        personal_endpoint.hostname(body.url)
    except ValueError as exc:
        raise HTTPException(422, "仅支持公网 HTTPS 地址，请移除账号、端口、查询参数及片段") from exc
    if body.kind in BOUND:
        await require(request, db, principal, None, "channel", "manage")
        if not body.channel_id:
            raise HTTPException(422, "请选择适用渠道")
        c = await db.get(Channel, body.channel_id, with_for_update=True)
        if (
            not c
            or c.status == ChannelStatus.ARCHIVED
            or c.personal_connection_id
            or c.compliance_level == ComplianceLevel.INTERNAL_EXPERIMENT
        ):
            raise HTTPException(422, "请选择未归档的非实验渠道")
        if body.kind == "trial" and (c.base_url or "").rstrip("/") != body.url:
            raise HTTPException(409, "试跑地址必须与当前渠道完全一致")
        await require_scope(db, body.url, personal=False)
        return c.name
    if body.channel_id or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,59}", body.name):
        raise HTTPException(422, "引用名称以英文字母开头，仅允许字母、数字、点、短横线与下划线")
    if body.kind == "subscription":
        await require(request, db, principal, None, "channel", "manage")
    if f"{body.kind}.{body.name}" in request.app.state.settings.gateway_targets:
        raise HTTPException(409, "该引用已由部署管理，请使用新名称")
    await require_scope(db, body.url, personal=False)
    return body.name


@router.get("")
async def list_endpoints(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[EndpointRecord]:
    await access(request, session, principal)
    rows = await session.execute(
        text("""
        SELECT *,applicant=:subject AS mine FROM service_endpoint
        ORDER BY created_at DESC,id
    """),
        dict(subject=principal.subject),
    )
    return [EndpointRecord.model_validate(r) for r in rows.mappings()]


@router.post("", status_code=201)
async def request_endpoint(
    body: EndpointRequest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> EndpointRecord:
    await access(request, session, principal, write=True)
    body.url = body.url.rstrip("/")
    name = await _validate(body, request, session, principal)
    values = dict(
        id=uuid4(),
        kind=body.kind,
        name=name,
        url=body.url,
        channel=body.channel_id,
        note=body.note,
        subject=principal.subject,
    )
    try:
        row = (
            (
                await session.execute(
                    text("""
           INSERT INTO service_endpoint(id,kind,name,channel_id,url,applicant,note,state)
           VALUES (:id,:kind,:name,:channel,:url,:subject,:note,'pending')
           RETURNING *,true AS mine
        """),
                    values,
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError as exc:
        raise HTTPException(409, "该用途已有生效或待复核的地址") from exc
    await audit.append(
        session,
        actor,
        "endpoint.request",
        "service_endpoint",
        str(row["id"]),
        after=dict(kind=body.kind, name=name, url=body.url),
        note=body.note,
    )
    await session.commit()
    return EndpointRecord.model_validate(row)


@router.post("/{key}/decision")
async def decide_endpoint(
    key: UUID,
    body: EndpointDecision,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> EndpointRecord:
    await access(request, session, principal, write=True)
    old = (
        (
            await session.execute(
                text("SELECT * FROM service_endpoint WHERE id=:key FOR UPDATE"), dict(key=key)
            )
        )
        .mappings()
        .first()
    )
    if not old:
        raise HTTPException(404, "未找到地址")
    if old["state"] != ("active" if body.action == "revoke" else "pending"):
        raise HTTPException(409, "状态已变更，请刷新")
    if body.action == "activate":
        if old["applicant"] == principal.subject:
            raise HTTPException(403, "请由另一位管理员复核")
        await _validate(
            EndpointRequest(**{k: old[k] for k in EndpointRequest.model_fields}),
            request,
            session,
            principal,
        )
    target = {"activate": "active", "revoke": "revoked", "reject": "rejected"}[body.action]
    row = (
        (
            await session.execute(
                text("""
        UPDATE service_endpoint SET state=:state,reviewer=:subject,
            reviewed_at=now(),decision_note=:note
        WHERE id=:key RETURNING *,applicant=:subject AS mine
    """),
                dict(state=target, subject=principal.subject, note=body.note, key=key),
            )
        )
        .mappings()
        .one()
    )
    await audit.append(
        session,
        actor,
        "endpoint." + body.action,
        "service_endpoint",
        str(key),
        before={"state": old["state"]},
        after={"state": target},
        note=body.note,
    )
    await session.commit()
    return EndpointRecord.model_validate(row)
