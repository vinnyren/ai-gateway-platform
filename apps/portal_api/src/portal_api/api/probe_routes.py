"""运行中心的五库抽检。实验管理权限保护基准与证据，普通渠道操作员无权访问。"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from gw_domain.plans import BILLING_TZ
from portal_api import audit, channels, supplier, supply_guard
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.models import AuditLog
from portal_api.probes import editor, receipts, service
from portal_api.probes.banks import SCORER
from portal_api.probes.service import ProbeBoard, ProbeReviewIn, ProbeRunIn, ProfileIn


async def _access(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "channel", "manage_experiment")
    await require(request, session, principal, None, "channel", "read")


router = APIRouter(prefix="/probes", dependencies=[Depends(_access)])
router.include_router(editor.router)


@router.get("/receipts/current")
def current_receipts(
    request: Request,
    input_micros: int = Query(ge=0, le=10**10),
    output_micros: int = Query(ge=0, le=10**10),
) -> list[receipts.Receipt]:
    try:
        return receipts.load(
            request.app.state.settings.probe_receipts_file, input_micros, output_micros
        )
    except (ValueError, TypeError, OSError, OverflowError, KeyError, RecursionError):
        raise HTTPException(422, "实测回执校验失败，请核对版本、用量、时序和重复记录") from None


@router.get("/evidence/{event_id}")
async def probe_evidence(session: SessionDep, actor: ActorDep, event_id: int) -> dict[str, Any]:
    row = await session.get(AuditLog, event_id)
    if not row or row.resource_type != service.RESOURCE:
        raise HTTPException(404, "验真证据不存在")
    result = {
        "id": row.id,
        "at": row.occurred_at,
        "actor": row.actor,
        "realm": row.realm,
        "action": row.action,
        "resource_type": row.resource_type,
        "resource_id": row.resource_id,
        "before": row.before,
        "request_id": row.request_id,
        "note": row.note,
        "data": row.after,
        "hash": row.hash,
        "previous_hash": row.prev_hash,
    }
    await audit.append(session, actor, "probe.export", "probe_access", str(row.id))
    await session.commit()
    return result


@router.get("/{channel_id}/dataset")
async def probe_dataset(
    session: SessionDep, actor: ActorDep, channel_id: uuid.UUID
) -> dict[str, Any]:
    channel = await service.target(session, channel_id)
    month = datetime.now(BILLING_TZ).strftime("%Y-%m")
    dataset, items = await editor.snapshot(session, channel.id, month)
    await audit.append(
        session, actor, "probe.dataset", "probe_access", str(channel.id), after={"dataset": dataset}
    )
    await session.commit()
    return {
        "dataset": dataset,
        "scorer": SCORER,
        "channel_id": channel.id,
        "model": channel.model,
        "version": channel.upstream_model,
        "temperature": 0,
        "seed": 7,
        "tag": "probe",
        "items": [{"key": q.key, "prompt": q.prompt, "difficulty": q.difficulty} for q in items],
    }


@router.get("/{channel_id}")
async def probe_board(session: SessionDep, actor: ActorDep, channel_id: uuid.UUID) -> ProbeBoard:
    channel = await service.target(session, channel_id)
    state = await service.board(session, channel, datetime.now(BILLING_TZ))
    await audit.append(session, actor, "probe.read", "probe_access", str(channel_id))
    await session.commit()
    return state


async def _change(
    session: SessionDep,
    actor: ActorDep,
    channel_id: uuid.UUID,
    body: ProfileIn | ProbeRunIn | ProbeReviewIn,
    request: Request | None = None,
    admin: LiteLLMDep | None = None,
) -> int:
    channel = await service.target(session, channel_id, lock=True)
    at = datetime.now(BILLING_TZ)
    state = await service.board(session, channel, at, body.revision)
    try:
        if isinstance(body, ProfileIn):
            event = await service.profile(session, actor, channel, state, body, at)
        elif isinstance(body, ProbeRunIn):
            event = await service.run(session, actor, channel, state, body, at)
        else:
            event = await service.review(session, actor, state, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    isolate = (await supplier.load(session, channel_id)).gated and isinstance(
        body, (ProfileIn, ProbeRunIn)
    )
    if isinstance(body, ProbeRunIn):
        updated = await service.board(session, channel, at)
        if event in updated.pending and updated.profile:
            isolate = await supply_guard.verification(
                session, channel.id, event, updated.profile.sandbox
            )
    await session.commit()
    if isolate and request and admin:
        await channels.project(
            request.app.state.sessionmaker, admin, request.app.state.channel_box, channel.id
        )
    return event


@router.post("/{channel_id}/profiles", status_code=201)
async def probe_profile(
    session: SessionDep,
    actor: ActorDep,
    channel_id: uuid.UUID,
    body: ProfileIn,
    request: Request,
    admin: LiteLLMDep,
) -> int:
    return await _change(session, actor, channel_id, body, request, admin)


@router.post("/{channel_id}/runs", status_code=201)
async def probe_run(
    session: SessionDep,
    actor: ActorDep,
    channel_id: uuid.UUID,
    body: ProbeRunIn,
    request: Request,
    admin: LiteLLMDep,
) -> int:
    return await _change(session, actor, channel_id, body, request, admin)


@router.post("/{channel_id}/reviews", status_code=201)
async def probe_review(
    session: SessionDep, actor: ActorDep, channel_id: uuid.UUID, body: ProbeReviewIn
) -> int:
    return await _change(session, actor, channel_id, body)


@router.post("/{channel_id}/dispatch", status_code=201)
async def event_inspection(
    channel_id: uuid.UUID,
    body: service.ProbeChange,
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> int:
    from portal_api.probes import collector

    channel = await service.target(session, channel_id, lock=True)
    at = datetime.now(BILLING_TZ)
    state = await service.board(session, channel, at, body.revision)
    if any(e.id in state.awaiting and e.trigger == "event" for e in state.history):
        raise HTTPException(409, "已有事件抽检待采样，请先完成该任务")
    job = await service.run(
        session,
        actor,
        channel,
        state,
        ProbeRunIn(revision=body.revision, note=body.note, scenario="normal"),
        at,
        event=True,
    )
    await session.commit()
    app = request.app.state
    if state.profile and not state.profile.sandbox:
        try:
            await collector.dispatch(app.sessionmaker, app.settings, channel_id, job, actor)
        finally:
            await channels.project(app.sessionmaker, admin, app.channel_box, channel_id)
    return job
