"""Lens 开发者工作台。读写仅限全局员工权限。审计不记录正文、凭证和模型输出。"""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit, internal_models, lens_eval, lens_replay, lens_review, lens_traces
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.lens_eval import (
    CaseDraft,
    Label,
    LensEval,
    LensExperiment,
    LensLab,
    LensPrompt,
    LensPublish,
    PromptDraft,
    RowId,
)
from portal_api.lens_review import (
    LensInvestigation,
    LensReview,
    LensReviews,
    LensRule,
    LensSchedule,
    LensSignal,
    SignalDraft,
)
from portal_api.lens_traces import LensSpan, LensTrace, TraceId, validate_text


async def _log(
    session: SessionDep,
    actor: ActorDep,
    action: str,
    target: int | str = "platform",
    **summary: Any,
) -> None:
    await audit.append(session, actor, f"lens.{action}", "lens", str(target), after=summary)
    await session.commit()


async def _access(
    request: Request, session: SessionDep, principal: PrincipalDep, actor: ActorDep
) -> AsyncIterator[None]:
    try:
        if principal.realm != STAFF_REALM:
            raise HTTPException(403, "仅限员工访问")
        await require(request, session, principal, None, "observability", "read")
        if not await internal_models.visible(request, session, principal):
            from sqlalchemy import text

            refs = await session.execute(
                text("""
                SELECT request_id,evidence->>'link' FROM internal_call_receipt
            """),
            )
            request.state.restricted = {v for pair in refs for v in pair if v}
            if request.path_params.get("trace_id") in request.state.restricted:
                raise HTTPException(403, "无内部回执查看权限")
        if request.scope["route"].name in {"apply_replay", "list_replays", "export_replay"}:
            await require(request, session, principal, None, "audit", "read")
        elif request.method != "GET":
            await require(request, session, principal, None, "integration", "manage")
        yield
    except (HTTPException, RequestValidationError) as exc:
        await session.rollback()
        await _log(
            session,
            actor,
            "denied",
            route=request.scope["route"].path,
            status=exc.status_code if isinstance(exc, HTTPException) else 422,
        )
        if isinstance(exc, RequestValidationError):
            raise HTTPException(422, "请检查输入格式、必填项和敏感信息") from exc
        raise


router = APIRouter(prefix="/api/v1/lens", dependencies=[Depends(_access)], tags=["Lens"])


def _ch(request: Request) -> ClickHouse:
    ch: ClickHouse | None = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(503, "未配置追踪存储")
    return ch


class LensSaved(BaseModel):
    id: int


async def store_spans(session: SessionDep, ch: ClickHouse, rows: list[dict[str, Any]]) -> int:
    await lens_replay.register(session, ch, rows)
    return await ch.insert("lens_span", rows)


@router.post("/v1/traces", response_class=Response)
async def ingest(request: Request, session: SessionDep, actor: ActorDep) -> Response:
    media = request.headers.get("content-type", "").split(";")[0].strip().lower()
    rows = await lens_traces.decode(request, media)
    try:
        count = await store_spans(session, _ch(request), rows)
    except (ClickHouseError, httpx.HTTPError) as exc:
        raise HTTPException(503, "追踪写入暂不可用") from exc
    await _log(session, actor, "ingest", steps=count)
    return Response(b"{}" if media == "application/json" else b"", media_type=media)


@router.get("/traces")
async def traces(
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    hours: Annotated[int, Query(ge=1, le=336)] = 336,
    model: Annotated[str, Query(max_length=256)] = "",
    q: Annotated[str, Query(pattern="^[a-f0-9]{0,32}$")] = "",
    errors: bool = False,
    session_only: bool = False,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> list[LensTrace]:
    if session_only and len(q) != 16:
        raise HTTPException(422, "按会话检索需要完整的 16 位摘要")
    rows = await lens_traces.recent(
        _ch(request),
        hours=hours,
        model=model,
        query=q,
        session_only=session_only,
        errors=errors,
        limit=51,
        offset=offset,
    )
    restricted: set[str] = getattr(request.state, "restricted", set())
    rows = [r for r in rows if r.trace_id not in restricted]
    await _log(session, actor, "traces", hours=hours, count=len(rows))
    return rows


@router.get("/traces/{trace_id}")
async def trace_steps(
    request: Request, session: SessionDep, actor: ActorDep, trace_id: TraceId
) -> list[LensSpan]:
    rows = await lens_traces.steps(_ch(request), [trace_id], include_cost=True)
    if not rows:
        raise HTTPException(404, "追踪不存在或已超过保留期")
    await _log(session, actor, "steps", trace_id, count=len(rows))
    return rows


@router.get("/signals")
async def signals(session: SessionDep, actor: ActorDep) -> list[LensSignal]:
    rows = await lens_review.signals(session)
    await _log(session, actor, "signals", count=len(rows))
    return rows


@router.post("/signals")
async def flag(
    request: Request, session: SessionDep, actor: ActorDep, body: SignalDraft
) -> LensSignal:
    rows = await lens_traces.steps(_ch(request), [body.trace_id])
    step = next((s for s in rows if s.span_id == body.span_id), None)
    if not step:
        raise HTTPException(404, "找不到引用的步骤")
    result = await lens_review.record(session, step, body.category)
    await _log(session, actor, "signal", result.id, category=result.category)
    return result


@router.get("/investigations")
async def reviews(session: SessionDep, actor: ActorDep) -> LensReviews:
    rows = await lens_review.reviews(session)
    await _log(session, actor, "investigations")
    return rows


@router.post("/investigations")
async def investigate(
    request: Request, session: SessionDep, actor: ActorDep, body: LensReview
) -> LensInvestigation:
    result = await lens_review.investigate(session, _ch(request), body, actor)
    await _log(session, actor, "review", result.id, reviewed=result.reviewed)
    return result


@router.post("/schedules")
async def schedule(session: SessionDep, actor: ActorDep, body: LensRule) -> LensSchedule:
    result = await lens_review.schedule(session, body)
    await _log(session, actor, "schedule", result.id, **body.model_dump())
    return result


@router.patch("/schedules/{job_id}")
async def toggle(
    session: SessionDep, actor: ActorDep, job_id: RowId, enabled: bool
) -> LensSchedule:
    result = await lens_review.toggle(session, job_id, enabled)
    await _log(session, actor, "toggle", job_id, enabled=enabled)
    return result


@router.get("/lab")
async def lab(session: SessionDep, actor: ActorDep) -> LensLab:
    data = await lens_eval.lab(session)
    await _log(session, actor, "lab")
    return data


@router.post("/prompts")
async def draft(session: SessionDep, actor: ActorDep, body: PromptDraft) -> LensSaved:
    key = await lens_eval.save_prompt(session, body)
    await _log(session, actor, "draft", key)
    return LensSaved(id=key)


@router.post("/releases")
async def publish(session: SessionDep, actor: ActorDep, body: LensPublish) -> LensSaved:
    await lens_eval.publish(session, body)
    await _log(session, actor, "publish", body.prompt_id, previous=body.previous_id)
    return LensSaved(id=body.prompt_id)


@router.get("/prompts/{name}/live")
async def live(session: SessionDep, actor: ActorDep, name: Label) -> LensPrompt:
    result = await lens_eval.resolve(session, name)
    await _log(session, actor, "resolve", result.id)
    return result


@router.post("/cases")
async def add_case(
    request: Request, session: SessionDep, actor: ActorDep, body: CaseDraft
) -> LensSaved:
    if body.trace_id and not await lens_traces.steps(_ch(request), [body.trace_id]):
        raise HTTPException(404, "追踪不存在或已过期")
    key = await lens_eval.save_case(session, body)
    await _log(session, actor, "case", key)
    return LensSaved(id=key)


@router.post("/evaluations")
async def evaluate(session: SessionDep, actor: ActorDep, body: LensExperiment) -> LensEval:
    result = await lens_eval.evaluate(session, body, actor)
    await _log(
        session, actor, "evaluation", result.id, passed=result.report.passed, mode=result.mode
    )
    return result


@router.get("/gates/{sha}")
async def gate(
    session: SessionDep,
    actor: ActorDep,
    sha: Annotated[str, Path(pattern=r"^[0-9a-f]{40}$")],
    dataset: Label,
    baseline_id: RowId,
    min_quality: Annotated[int, Query(ge=0, le=100)],
    max_p95_ms: Annotated[int, Query(ge=1, le=86400000)],
    max_cost_micros: Annotated[int, Query(ge=0, le=10**14)],
) -> lens_eval.LensGate:
    result = await lens_eval.check_gate(
        session, sha, dataset, baseline_id, min_quality, max_p95_ms, max_cost_micros
    )
    await _log(
        session, actor, "pr_gate", result.evaluation_id or "missing", passed=result.passed, sha=sha
    )
    return result


class ReplayPurpose(BaseModel, extra="forbid"):
    reason: str


@router.get("/traces/{trace_id}/replay")
async def list_replays(
    trace_id: TraceId, session: SessionDep, actor: ActorDep
) -> list[lens_replay.ReplayTicket]:
    data = await lens_replay.tickets(session, trace_id, actor)
    await _log(session, actor, "list_replays", trace_id, count=len(data))
    return data


@router.post("/traces/{trace_id}/replay", status_code=201)
async def apply_replay(
    trace_id: TraceId, body: ReplayPurpose, request: Request, session: SessionDep, actor: ActorDep
) -> uuid.UUID:
    try:
        reason = validate_text(body.reason)
        if not reason or len(reason) > 200:
            raise ValueError
    except ValueError as exc:
        raise HTTPException(422, "请填写不含敏感信息且不超过 200 字的用途") from exc
    return await lens_replay.request_export(session, _ch(request), trace_id, actor, reason)


@router.post("/traces/{trace_id}/replay/{approval_id}")
async def export_replay(
    trace_id: TraceId,
    approval_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    response: Response,
) -> lens_replay.SealedProof:
    data = await lens_replay.download(session, _ch(request), trace_id, actor, approval_id)
    response.headers["Cache-Control"] = "no-store"
    return data
