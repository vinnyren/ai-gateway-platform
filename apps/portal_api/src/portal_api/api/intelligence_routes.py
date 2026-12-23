"""P-26 智能观测。客户端仅能引用服务端计算的建议，不能提交或覆盖规则。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field
from sqlalchemy import text

from portal_api import (
    approvals,
    audit,
    lens_effect,
    lens_intelligence,
    lens_policy,
    lens_pricing,
    lens_quality,
)
from portal_api.api.deps import ActorDep, SessionDep
from portal_api.api.lens_routes import _access, _log
from portal_api.lens_eval import Label, LensInput
from portal_api.lens_intelligence import LensAnalysis, fingerprint
from portal_api.lens_policy import LENS_GUARD, LensChange, LensHistory, LensProposal
from portal_api.lens_traces import validate_text

router = APIRouter(
    prefix="/api/v1/lens/intelligence", dependencies=[Depends(_access)], tags=["Lens"]
)
router.include_router(lens_quality.router)
router.include_router(lens_pricing.router)
router.include_router(lens_effect.router)
Note = Annotated[str, Field(min_length=1, max_length=2000), AfterValidator(validate_text)]


class IntelligenceReport(BaseModel):
    analysis: LensAnalysis
    proposals: list[LensProposal]
    history: list[LensHistory]
    more: bool


class LensDisposition(LensInput):
    action: Literal["adopt", "dismiss"]
    model: Label
    version: int = Field(ge=0, le=2147483647)
    hours: int = Field(ge=1, le=168)
    until: AwareDatetime
    fingerprint: str = Field(pattern="^[0-9a-f]{64}$")
    reason: Note


class LensRollback(LensInput):
    model: Label
    version: int = Field(ge=1, le=2147483647)
    restore_version: int = Field(ge=0, le=2147483647)
    reason: Note


class LensReceipt(BaseModel):
    approval_id: uuid.UUID | None


@router.get("")
async def dashboard(
    request: Request, session: SessionDep, actor: ActorDep, hours: int = Query(24, ge=1, le=168)
) -> IntelligenceReport:
    result = await lens_intelligence.analyze(session, request.app.state.clickhouse, hours)
    found = [row for row in result.metrics if row.state == "alert"]
    proposals = await lens_policy.proposals(session, found[:50], hours, result.until)
    settings = request.app.state.settings
    history = await lens_policy.history(session, settings.gateway_valkey_url or settings.valkey_url)
    await _log(
        session,
        actor,
        "intelligence",
        hours=hours,
        alerts=len(found),
        proposals=[p.fingerprint for p in proposals],
    )
    return IntelligenceReport(
        analysis=result, proposals=proposals, history=history, more=len(found) > 50
    )


@router.post("/decisions", status_code=201)
async def decide(
    body: LensDisposition, request: Request, session: SessionDep, actor: ActorDep
) -> LensReceipt:
    # 锁定阅读时的窗口，后续流量不使操作者面前的建议持续失效。
    age = datetime.now(UTC) - body.until
    if not timedelta(0) <= age <= timedelta(minutes=15):
        raise HTTPException(409, "观测窗口已过期，请刷新后复核")
    report = await lens_intelligence.analyze(
        session, request.app.state.clickhouse, body.hours, end=body.until
    )
    row = next(
        (
            r
            for r in report.metrics
            if r.state == "alert"
            and r.model == body.model
            and fingerprint(r, body.hours, body.version) == body.fingerprint
        ),
        None,
    )
    if row is None:
        raise HTTPException(409, "证据已变化或样本已过期，请刷新后复核")
    await lens_policy.lock_model(session, body.model)
    [proposal] = await lens_policy.proposals(session, [row], body.hours, body.until)
    if proposal.status != "open" or proposal.fingerprint != body.fingerprint:
        raise HTTPException(409, "该建议已处理、版本已变化或模型有待处理的审批")
    approval_id = None
    if body.action == "adopt":
        change = LensChange(
            proposal=proposal, restore_version=None, rules=proposal.rules, summary=proposal.advice
        )
        try:
            approval_id = (
                await approvals.submit(session, actor, LENS_GUARD, body.model, change, body.reason)
            ).id
        except approvals.ApprovalError as exc:
            raise HTTPException(exc.code, str(exc)) from exc
    await session.execute(
        text("""
        INSERT INTO lens_decision(fingerprint,evidence,actor,reason,approval_id)
        VALUES (:key,CAST(:evidence AS jsonb),:actor,:reason,:approval)
    """),
        {
            "key": proposal.fingerprint,
            "evidence": proposal.model_dump_json(),
            "actor": actor.subject,
            "reason": body.reason,
            "approval": approval_id,
        },
    )
    await audit.append(
        session,
        actor,
        "lens." + body.action,
        "lens_decision",
        proposal.fingerprint,
        after={"approval": approval_id, "proposal": proposal.model_dump()},
        note=body.reason,
    )
    await session.commit()
    return LensReceipt(approval_id=approval_id)


@router.post("/rollbacks", status_code=201)
async def rollback(body: LensRollback, session: SessionDep, actor: ActorDep) -> LensReceipt:
    await lens_policy.lock_model(session, body.model)
    current = await lens_policy.version_of(session, body.model)
    if (
        body.version != current.version
        or body.restore_version >= current.version
        or await lens_policy.awaiting(session, body.model)
    ):
        raise HTTPException(409, "仅能回滚无待审、无待下发的当前版本，请刷新")
    try:
        target = await lens_policy.version_of(session, body.model, body.restore_version)
        if target.rules == current.rules:
            raise HTTPException(409, "与当前护栏相同")
        payload = LensChange(
            proposal=None,
            restore_version=target.version,
            rules=target.rules,
            summary=f"恢复 V{target.version} 的模型护栏，新建 V{current.version + 1}",
        )
        item = await approvals.submit(session, actor, LENS_GUARD, body.model, payload, body.reason)
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()
    return LensReceipt(approval_id=item.id)
