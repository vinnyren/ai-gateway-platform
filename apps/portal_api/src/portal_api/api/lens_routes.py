"""Lens 开发者工作台。读写仅限全局员工权限。审计不记录正文、凭证和模型输出。"""

from collections.abc import AsyncIterator
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel

from gw_contracts.clickhouse import ClickHouse, ClickHouseError
from portal_api import audit, lens_eval, lens_review, lens_traces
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
from portal_api.lens_traces import LensSpan, LensTrace, TraceId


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
        if request.method != "GET":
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


@router.post("/v1/traces", response_class=Response)
async def ingest(request: Request, session: SessionDep, actor: ActorDep) -> Response:
    media = request.headers.get("content-type", "").split(";")[0].strip().lower()
    rows = await lens_traces.decode(request, media)
    try:
        count = await _ch(request).insert("lens_span", rows)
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
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> list[LensTrace]:
    rows = await lens_traces.recent(
        _ch(request), hours=hours, model=model, query=q, errors=errors, limit=51, offset=offset
    )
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
