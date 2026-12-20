"""使用合成样例的命中结果进行人工复核。标注回流产生候选评分，不修改线上路由。"""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.cost_routing import CostInput
from gw_domain.catalog import ComplianceLevel
from portal_api import audit
from portal_api.api import routing_routes
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.api.lens_routes import _log
from portal_api.lens_eval import LensEval, LensInput, RowId
from portal_api.lens_traces import validate_text
from portal_api.models import Channel, ChannelStatus
from portal_api.routing_simulation import RoutingChange, RoutingSubmission

router = APIRouter()
Note = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(validate_text)]


class Annotation(LensInput):
    evaluation: RowId
    item: RowId
    channel_id: UUID
    score: int = Field(ge=0, le=100, strict=True)
    reason: Note


class ReviewCase(BaseModel):
    evaluation: int
    model: str
    mode: str
    dataset: str
    item: int
    trace_id: str | None
    sample: str
    expected: str
    automated: int
    channel: str | None
    score: int | None
    actor: str | None
    reason: str | None


class Rating(BaseModel):
    channel_id: UUID
    channel: str
    model: str
    ready: bool
    samples: int
    automated: float | None
    human: float | None
    verification: float | None
    quality: int | None
    revision: int


class RatingRequest(LensInput):
    channel_id: UUID
    revision: RowId
    quality: int = Field(strict=True, ge=0, le=100)
    reason: Note


class RatingChange(BaseModel):
    simulation_id: int
    evidence: Rating
    created_at: datetime
    actor: str
    previous: int
    status: str
    strategy: str
    affected: int


class QualityPanel(BaseModel):
    cases: list[ReviewCase]
    channels: list[Rating]
    changes: list[RatingChange]
    more: bool


async def cases(session: AsyncSession) -> list[ReviewCase]:
    # 匹配向量在评测保存时冻结。只显示合成输入和预期答案，不保留模型输出。
    data = (
        await session.execute(
            text("""
        SELECT e.id AS evaluation,e.report->'candidate'->>'model' AS model,e.mode,
            e.dataset,c.id AS item,c.trace_id,c.sample,c.expected,
            CASE WHEN e.report->'candidate'->'misses' @> jsonb_build_array(c.id)
                 THEN 0 ELSE 100 END AS automated,
            ch.name AS channel,l.score,l.actor,l.reason
        FROM (SELECT * FROM lens_eval ORDER BY id DESC LIMIT 100) e
        CROSS JOIN LATERAL jsonb_array_elements_text(e.report->'case_ids') ids(id)
        JOIN lens_case c ON c.id=CAST(ids.id AS bigint)
        LEFT JOIN lens_label l ON l.evaluation=e.id AND l.item=c.id
        LEFT JOIN channel ch ON ch.id=l.channel_id
        ORDER BY e.id DESC,c.id LIMIT 501
    """)
        )
    ).mappings()
    return [ReviewCase.model_validate(r) for r in data]


async def ratings(session: AsyncSession, channel: UUID | None = None) -> list[Rating]:
    rows = await session.execute(
        text("""
        SELECT c.id channel_id,c.name channel,c.model,
           c.projection_error IS NULL AND c.projected_at IS NOT NULL AS ready,
           count(l.id) samples,avg(l.automated) automated,avg(l.score) human,
           coalesce(max(l.id),0) revision,
           CASE WHEN k.synchronized_at>=:start THEN CAST(k.adjustment->>'quality' AS float)
           END AS verification
        FROM channel c LEFT JOIN lens_label l ON l.channel_id=c.id AND l.created_at>=:start
        LEFT JOIN channel_control k ON k.channel_id=c.id
        WHERE c.status='active' AND c.compliance_level!='internal_experiment'
            AND (CAST(:key AS uuid) IS NULL OR c.id=:key)
        GROUP BY c.id,k.synchronized_at,k.adjustment
        ORDER BY count(l.id) DESC,c.model,c.name LIMIT 500
    """),
        {"start": datetime.now(UTC) - timedelta(days=7), "key": channel},
    )
    result = []
    for row in rows.mappings():
        item = Rating.model_validate({**row, "quality": None})
        if item.human is not None and item.automated is not None:
            components = [item.automated, item.human]
            if item.verification is not None:
                components.append(item.verification)
            item.quality = round(sum(components) / len(components))
        result.append(item)
    return result


async def changes(session: AsyncSession) -> list[RatingChange]:
    rows = await session.execute(
        text("""
        SELECT t.*,a.actor,CAST(a.after->>'previous' AS bigint) AS previous,
          a.after->'policy'->>'strategy' AS strategy,
          (SELECT coalesce(max(id),0) FROM audit_log WHERE action='routing.revision') AS revision,
          CAST(a.after->>'affected_calls' AS bigint) AS affected,
          coalesce((SELECT x.action FROM audit_log x
          WHERE x.resource_id=CAST(t.simulation_id AS text)
          AND x.action IN ('routing.submit','routing.approve','routing.reject','routing.withdraw')
          ORDER BY x.id DESC LIMIT 1),'routing.simulate') AS status
        FROM lens_rating t JOIN audit_log a ON a.id=t.simulation_id
        ORDER BY simulation_id DESC LIMIT 50
    """)
    )
    result = []
    for r in rows.mappings():
        item = RatingChange.model_validate(r)
        if item.status in {"routing.simulate", "routing.submit"} and item.previous != r["revision"]:
            item.status = "stale"
        result.append(item)
    return result


@router.get("/quality")
async def quality(session: SessionDep, actor: ActorDep) -> QualityPanel:
    items = await cases(session)
    result = QualityPanel(
        cases=items[:500],
        more=len(items) > 500,
        channels=await ratings(session),
        changes=await changes(session),
    )
    await _log(session, actor, "quality", cases=len(result.cases))
    return result


@router.post("/quality", status_code=201)
async def annotate(body: Annotation, session: SessionDep, actor: ActorDep) -> int:
    raw = (
        (
            await session.execute(
                text("SELECT * FROM lens_eval WHERE id=:key"), {"key": body.evaluation}
            )
        )
        .mappings()
        .first()
    )
    if not raw:
        raise HTTPException(404, "评测记录不存在")
    run = LensEval.model_validate(raw)
    if body.item not in run.report.case_ids:
        raise HTTPException(422, "该样例不属于本次评测")
    channel = await session.get(Channel, body.channel_id, with_for_update=True)
    if (
        not channel
        or channel.status != ChannelStatus.ACTIVE
        or channel.compliance_level == ComplianceLevel.INTERNAL_EXPERIMENT
        or channel.model != run.report.candidate.model
    ):
        raise HTTPException(409, "请选择与候选模型匹配的正式渠道")
    automated = 0 if body.item in run.report.candidate.misses else 100
    key = await session.scalar(
        text("""
        INSERT INTO lens_label(evaluation,item,channel_id,automated,score,reason,actor)
        VALUES(:evaluation,:item,:channel_id,:auto,:score,:reason,:actor)
        ON CONFLICT DO NOTHING RETURNING id
    """),
        body.model_dump() | {"auto": automated, "actor": actor.subject},
    )
    if key is None:
        raise HTTPException(409, "本次评测的该样例已有复核结果")
    await audit.append(
        session,
        actor,
        "lens.annotate",
        "lens_label",
        str(key),
        after=body.model_dump(exclude={"reason"}) | {"automated": automated},
        note=body.reason,
    )
    await session.commit()
    return int(key)


@router.post("/ratings", status_code=201)
async def simulate_rating(
    body: RatingRequest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> int:
    await require(request, session, principal, None, "integration", "read")
    choices = await ratings(session, body.channel_id)
    if (
        not choices
        or (item := choices[0]).revision != body.revision
        or item.quality != body.quality
    ):
        raise HTTPException(409, "渠道评分已变化，请刷新")
    board = await routing_routes.routing_state(request, session, litellm, principal)
    if not any(d.name == item.channel and d.ready for d in board.deployments):
        raise HTTPException(409, "请先核查渠道上线与投影状态")
    plan = board.policy.cost_plan
    scores = {r.channel: r for r in plan.channels}
    current = scores.get(item.channel)
    if current and current.quality == body.quality:
        raise HTTPException(409, "当前路由已使用该质量分")
    scores[item.channel] = CostInput(
        channel=item.channel,
        quality=body.quality,
        retry_percent=current.retry_percent if current else 0,
    )
    if len(scores) > 256:
        raise HTTPException(409, "已达到路由评分渠道上限")
    policy = board.policy.model_copy(
        update={"cost_plan": plan.model_copy(update={"channels": list(scores.values())})}
    )
    note = f"抽检标注 #{item.revision} · {item.channel} · {item.samples} 条 · {body.reason}"
    change = RoutingChange(
        previous=board.revision, observed=board.observed, policy=policy, note=note[:300]
    )
    result = await routing_routes.simulate_routing(
        change, request, session, principal, actor, litellm
    )
    await session.execute(
        text("""
        INSERT INTO lens_rating(simulation_id,channel_id,evidence)
        VALUES(:id,:key,CAST(:report AS jsonb))
    """),
        {"id": result.simulation_id, "key": item.channel_id, "report": item.model_dump_json()},
    )
    await _log(
        session,
        actor,
        "rating",
        result.simulation_id,
        channel=item.channel,
        score=item.quality,
        revision=item.revision,
    )
    return result.simulation_id


@router.post("/ratings/{simulation_id}/submit")
async def submit_rating(
    simulation_id: RowId,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> int:
    await require(request, session, principal, None, "integration", "read")
    row = await session.scalar(
        text("SELECT evidence FROM lens_rating WHERE simulation_id=:key"), {"key": simulation_id}
    )
    if not row:
        raise HTTPException(404, "未找到抽检评分仿真")
    rating = Rating.model_validate(row)
    channel = await session.get(Channel, rating.channel_id, with_for_update=True)
    if not channel or await ratings(session, rating.channel_id) != [rating]:
        raise HTTPException(409, "七日样本或验真分已变化，请重新仿真")
    await routing_routes.submit_routing(
        RoutingSubmission(simulation_id=simulation_id), request, session, principal, actor, litellm
    )
    return simulation_id
