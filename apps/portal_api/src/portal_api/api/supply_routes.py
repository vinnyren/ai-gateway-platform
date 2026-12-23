"""渠道巡检、自动摘除策略及内部工单。"""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from gw_domain.catalog import ComplianceLevel
from gw_domain.plans import BILLING_TZ
from portal_api import audit, channels, supply_guard
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.models import Channel, ChannelStatus
from portal_api.probes import service
from portal_api.supply_guard import GuardRule, GuardStatus

router = APIRouter(prefix="/channels/{channel_id}/guard")


class SupplyOrder(BaseModel):
    id: int
    category: str
    severity: str
    summary: str
    evidence: str
    opened_at: datetime
    closed_at: datetime | None
    resolution: str | None
    resolved_by: str | None


class GuardBoard(BaseModel):
    status: GuardStatus
    orders: list[SupplyOrder]


class GuardAction(BaseModel, extra="forbid", str_strip_whitespace=True):
    revision: int = Field(ge=0)
    note: str = Field(min_length=1, max_length=240)


class GuardEdit(GuardAction, GuardRule):
    pass


async def _lock(
    key: UUID, request: Request, session: SessionDep, principal: PrincipalDep, revision: int
) -> tuple[Channel, GuardStatus]:
    await require(request, session, principal, None, "channel", "manage")
    channel = await session.get(Channel, key, with_for_update=True)
    if not channel:
        raise HTTPException(404, "渠道不存在")
    if channel.personal_connection_id:
        raise HTTPException(403, "个人套餐不支持自动巡检")
    if channel.compliance_level == ComplianceLevel.INTERNAL_EXPERIMENT:
        await require(request, session, principal, None, "channel", "manage_experiment")
    if channel.status == ChannelStatus.ARCHIVED:
        raise HTTPException(409, "已归档渠道只读")
    status = await supply_guard.current(session, key)
    if revision != status.revision:
        raise HTTPException(409, "巡检或处置状态已变化，请刷新后重试")
    return channel, status


async def _commit(
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    admin: LiteLLMDep,
    channel: Channel,
    status: GuardStatus,
    action: str,
    note: str,
) -> GuardStatus:
    await audit.append(
        session,
        actor,
        "supply." + action,
        "channel",
        str(channel.id),
        after=status.model_dump(),
        note=note,
    )
    await session.commit()
    await channels.project(
        request.app.state.sessionmaker, admin, request.app.state.channel_box, channel.id
    )
    return status


@router.get("")
async def guard_board(
    channel_id: UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> GuardBoard:
    await require(request, session, principal, None, "channel", "read")
    channel = await session.get(Channel, channel_id)
    if not channel or channel.personal_connection_id:
        raise HTTPException(404, "渠道不存在")
    rows = await session.execute(
        text("""
        SELECT * FROM supply_order WHERE channel_id=:key
        ORDER BY closed_at IS NULL DESC,id DESC LIMIT 100
    """),
        {"key": channel_id},
    )
    return GuardBoard(
        status=await supply_guard.current(session, channel_id),
        orders=[SupplyOrder.model_validate(row) for row in rows.mappings()],
    )


@router.put("")
async def guard_edit(
    channel_id: UUID,
    body: GuardEdit,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> GuardStatus:
    channel, status = await _lock(channel_id, request, session, principal, body.revision)
    if status.verify_hold != body.verify_hold:
        await require(request, session, principal, None, "channel", "manage_experiment")
    now = datetime.now(UTC)
    if body.contract_end and body.contract_end != status.contract_end and body.contract_end <= now:
        raise HTTPException(422, "新的合同到期时间应晚于当前时间")
    if status.automatic != body.automatic:
        status.failures = status.successes = 0
    status = GuardStatus.model_validate(status.model_dump() | body.model_dump(exclude={"note"}))
    await supply_guard.save(session, channel_id, status)
    await supply_guard.expiry(session, channel, status, now)
    return await _commit(request, session, actor, admin, channel, status, "configure", body.note)


@router.post("/check")
async def guard_check(
    channel_id: UUID,
    body: GuardAction,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> GuardStatus:
    channel, status = await _lock(channel_id, request, session, principal, body.revision)
    app = request.app.state
    cache_url = app.settings.gateway_valkey_url or app.settings.valkey_url
    circuits = await supply_guard.circuits(cache_url, [channel.name])
    if channel.name in circuits:
        await supply_guard.circuit_order(session, channel_id, circuits[channel.name])
    await supply_guard.check(
        session,
        channel,
        status,
        app.channel_box,
        getattr(app, "model_trial_transport", None),
        production=app.settings.env == "prod",
        manual=True,
    )
    return await _commit(request, session, actor, admin, channel, status, "check", body.note)


@router.post("/resume")
async def guard_resume(
    channel_id: UUID,
    body: GuardAction,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> GuardStatus:
    channel, status = await _lock(channel_id, request, session, principal, body.revision)
    if status.state not in ("held", "open") or channel.status != ChannelStatus.ACTIVE:
        raise HTTPException(409, "仅可恢复已启用且被预案摘除的渠道")
    now = datetime.now(UTC)
    if any(end and end <= now for end in (channel.secret_expires_at, status.contract_end)):
        raise HTTPException(409, "请先更新过期合同或轮换凭证")
    if status.last_probe:
        await require(request, session, principal, None, "channel", "manage_experiment")
        board = await service.board(session, channel, now.astimezone(BILLING_TZ))
        if board.admission != "eligible":
            raise HTTPException(409, "需完成验真复核并通过正式复测")
    from portal_api import supplier

    if reason := await supplier.block_reason(
        session, channel, await supplier.load(session, channel_id)
    ):
        raise HTTPException(409, reason)
    status.state = "observing" if status.automatic else "normal"
    status.guard_reason = None
    status.last_probe = None
    status.observed_since = now
    status.failures = status.successes = 0
    await supply_guard.save(session, channel_id, status)
    await session.execute(
        text("SELECT dispatch_duty('supply',:key,'P3','已批准人工恢复渠道')"),
        {"key": f"resume:{channel.id}:{status.revision}"},
    )
    return await _commit(request, session, actor, admin, channel, status, "resume", body.note)


@router.post("/orders/{order_id}/resolve")
async def guard_resolve(
    channel_id: UUID,
    order_id: int,
    body: GuardAction,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> int:
    _, status = await _lock(channel_id, request, session, principal, body.revision)
    row = await session.scalar(
        text("""
        UPDATE supply_order SET closed_at=now(),resolution=:note,resolved_by=:actor
        WHERE channel_id=:key AND id=:id AND closed_at IS NULL RETURNING category
    """),
        {"key": channel_id, "id": order_id, "note": body.note, "actor": actor.subject},
    )
    if not row:
        raise HTTPException(409, "工单不可用或已处理，请刷新")
    if row in ("验真复核", "演练抽检"):
        await require(request, session, principal, None, "channel", "manage_experiment")
    if status.state in ("open", "held") and row in ("验真复核", "连续失败", "假恢复"):
        raise HTTPException(409, "请先排除故障并恢复渠道")
    await audit.append(
        session, actor, "supply.resolve", "supply_order", str(order_id), note=body.note
    )
    await session.commit()
    return order_id
