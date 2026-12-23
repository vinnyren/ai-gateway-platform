"""运营人员查看供应与采集状态，调价建议仍需通用审批。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from gw_domain.catalog import ComplianceLevel
from gw_domain.plans import BILLING_TZ
from portal_api import audit, channels, service_endpoints, supplier
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.models import Channel, ChannelStatus
from portal_api.probes import service
from portal_api.supplier import SupplierControl, SupplierPolicy, SupplierSample

router = APIRouter(prefix="/channels/{channel_id}/supplier")


class SupplierBoard(BaseModel):
    control: SupplierControl
    local: bool
    adapter: bool
    key_source: Literal["disabled", "local", "transit"]
    probe_service: bool
    blocked: str | None
    requirement: str | None
    weight: int
    rpm: int | None


class SupplierAction(BaseModel, extra="forbid", str_strip_whitespace=True):
    revision: int = Field(ge=0)
    action: Literal["save", "sync", "admit", "gate", "quote"]
    note: str = Field(min_length=1, max_length=240)
    policy: SupplierPolicy | None = None
    sample: SupplierSample | None = None


async def _channel(
    channel_id: UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    write: bool = False,
) -> Channel:
    await require(request, session, principal, None, "channel", "manage" if write else "read")
    c = await session.get(Channel, channel_id, with_for_update=write)
    if c is None:
        raise HTTPException(404, "渠道不存在")
    if c.personal_connection_id:
        raise HTTPException(403, "个人套餐不支持外部采集和商业准入")
    if write and c.status == ChannelStatus.ARCHIVED:
        raise HTTPException(409, "已归档渠道只读")
    if c.compliance_level == ComplianceLevel.INTERNAL_EXPERIMENT:
        await require(request, session, principal, None, "channel", "manage_experiment")
    return c


@router.get("")
async def supplier_board(
    channel_id: UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> SupplierBoard:
    c = await _channel(channel_id, request, session, principal)
    data = await supplier.load(session, c.id)
    settings = request.app.state.settings
    factor = data.adjustment.factor
    blocked = await supplier.block_reason(session, c, data)
    requirement = await supplier.admission_reason(
        session, c, approval=True, require_real=settings.env == "prod"
    )
    if c.created_by == principal.subject:
        requirement = "渠道创建人与准入复核人须分离"
    adapter = bool(
        supplier.hosted_port(settings, c)
        or await service_endpoints.bound(session, c.id, "supplier")
    ) or (c.name in settings.supplier_sources and settings.env == "prod")
    return SupplierBoard(
        control=data,
        local=settings.env != "prod" and not adapter and not session.info.get("real_gateway"),
        key_source="disabled"
        if request.app.state.channel_box is None
        else "transit"
        if settings.channel_transit_decrypt_url
        else "local",
        probe_service=bool(await service_endpoints.bound(session, c.id, "probe"))
        or (c.name in settings.probe_collectors and settings.env == "prod"),
        adapter=adapter,
        blocked=blocked,
        requirement=requirement,
        weight=0 if blocked else max(1, c.weight * factor // 100),
        rpm=max(1, c.rpm * factor // 100) if c.rpm and not blocked else None,
    )


@router.post("")
async def change_supplier(
    channel_id: UUID,
    body: SupplierAction,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> int:
    c = await _channel(channel_id, request, session, principal, True)
    data = await supplier.load(session, c.id)
    if body.revision != data.revision:
        raise HTTPException(409, "采集或审核状态已更新，请刷新")
    settings = request.app.state.settings
    before = data.model_dump()
    if body.action in ("gate", "admit"):
        await require(request, session, principal, None, "channel", "manage_experiment")
        if body.action == "gate":
            if data.gated:
                raise HTTPException(409, "已启用准入门禁")
            data.gated = True
        else:
            if not data.gated or c.status != ChannelStatus.ACTIVE:
                raise HTTPException(409, "仅处理已启用门禁的在用渠道")
            if actor.subject == c.created_by:
                raise HTTPException(403, "渠道创建人与准入复核人须分离")
            if reason := await supplier.admission_reason(
                session, c, approval=True, require_real=settings.env == "prod"
            ):
                raise HTTPException(409, reason)
            board = (
                await service.board(session, c, datetime.now(BILLING_TZ))
                if (c.model_kind.mode == "chat")
                else None
            )
            data.admitted = {
                "identity": supplier.identity(c),
                "actor": actor.subject,
                "profile": board.profile.id if board and board.profile else None,
                "at": datetime.now(BILLING_TZ).isoformat(),
            }
        await supplier.store(session, c.id, data)
    elif body.action == "quote":
        await require(request, session, principal, None, "price_book", "request")
        await supplier.submit(session, c, data, actor, body.note)
    else:
        if body.action == "save":
            if not body.policy:
                raise HTTPException(422, "请填写完整调速策略")
            if body.policy.auto_propose != data.policy.auto_propose:
                await require(request, session, principal, None, "price_book", "request")
            data.policy = body.policy
        if body.sample and (
            session.info.get("real_gateway")
            or settings.env == "prod"
            or body.action != "sync"
            or await service_endpoints.bound(session, c.id, "supplier")
        ):
            raise HTTPException(403, "仅隔离环境支持本地采集样本")
        if body.sample and data.policy.auto_propose:
            await require(request, session, principal, None, "price_book", "request")
        await supplier.sync(session, c, data, settings, body.sample)
        await supplier.propose_if_changed(session, c, data, actor)
    await audit.append(
        session,
        actor,
        "supplier." + body.action,
        "channel",
        str(channel_id),
        before=before,
        after=data.model_dump(),
        note=body.note,
    )
    await session.commit()
    if body.action != "quote":
        await channels.project(
            request.app.state.sessionmaker, admin, request.app.state.channel_box, c.id
        )
    return data.revision
