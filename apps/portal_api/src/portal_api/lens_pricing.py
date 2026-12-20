"""对有计量依据的成本异常，按同版完整结算样本测算保本倍率。仅创建价目申请。"""

import copy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import approvals, audit, lens_intelligence, lens_policy, price_book
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.lens_routes import _log
from portal_api.lens_eval import Label, LensInput
from portal_api.lens_intelligence import fingerprint
from portal_api.lens_quality import Note

router = APIRouter()


class LensPriceBasis(LensInput):
    model: Label
    version: int = Field(ge=0)
    hours: int = Field(ge=1, le=168)
    until: AwareDatetime
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class LensPricePreview(BaseModel):
    model: str
    version: int
    current: int | None
    suggested: int | None
    samples: int
    bill: int
    cost: int
    missing: int
    detail: str


class LensPriceApply(LensInput):
    basis: LensPriceBasis
    preview: LensPricePreview
    reason: Note


class LensPriceRecord(BaseModel):
    approval_id: UUID
    status: str
    created_at: datetime
    evidence: LensPriceApply


async def preview(
    request: Request, session: AsyncSession, body: LensPriceBasis
) -> LensPricePreview:
    if not timedelta(0) <= datetime.now(UTC) - body.until <= timedelta(minutes=15):
        raise HTTPException(409, "信号已过期，请刷新观测")
    if (await lens_policy.version_of(session, body.model)).version != body.version:
        raise HTTPException(409, "原建议的护栏版本已变化，请刷新")
    report = await lens_intelligence.analyze(
        session, request.app.state.clickhouse, body.hours, end=body.until
    )
    if not any(
        r.source == "usage"
        and r.kind == "cost"
        and r.model == body.model
        and r.state == "alert"
        and fingerprint(r, body.hours, body.version) == body.fingerprint
        for r in report.metrics
    ):
        raise HTTPException(409, "计量成本信号已变化，请刷新")
    book = await price_book.latest(session)
    content: dict[str, Any] = book.content if book else {}
    ratio = content.get("models", {}).get(body.model, {}).get("ratio_ppm")
    version = book.version if book else 0
    # 仅重估受本次模型倍率影响的调用，保留客户专属价、点数与套餐。
    exclusive = [org for org, spec in content.get("exclusive", {}).items() if body.model in spec]
    staged = False
    if "release" in price_book.PriceBookPublish.model_fields:
        staged = bool(
            await session.scalar(
                text("""
        SELECT EXISTS(SELECT 1 FROM price_release
          WHERE version=(SELECT max(version) FROM price_book)
          AND (starts>now() OR ends>now() OR (ends IS NULL AND cardinality(orgs)>0)))
        """)
            )
        )
    row = (
        await session.execute(
            text("""
        SELECT count(*) samples,coalesce(sum(bill_micros),0) bill,coalesce(sum(cost_micros),0) cost,
               count(*) FILTER (WHERE cost_micros IS NULL OR unpriced) missing
        FROM usage_record WHERE model=:model AND price_version=:version
          AND occurred_at>=:start AND occurred_at<:end AND succeeded
          AND plan_bucket_id IS NULL AND point_quote IS NULL
          AND CAST(customer_org_id AS text)<>ALL(CAST(:excluded AS text[]))
    """),
            {
                "model": body.model,
                "excluded": exclusive,
                "version": version,
                "start": body.until - timedelta(hours=body.hours),
                "end": body.until,
            },
        )
    ).one()
    total, cost = int(row.bill), int(row.cost)
    proposed = None
    if staged:
        detail = "存在待生效、灰度或限时价目，请先在价目表中确认发布阶段"
    elif not ratio:
        detail = "当前价目未包含对应基础模型"
    elif row.samples < 3 or row.missing or not total:
        detail = "当前价目至少需三条已定价、成本完整且合计账单为正的成功调用"
    elif total >= cost:
        detail = "样本账单覆盖成本，维持现价"
    else:
        proposed = (ratio * cost + total - 1) // total
        detail = (
            "按原倍率 × 成本合计 ÷ 账单合计向上取整。仅调整本模型基础倍率，未逐笔复算舍入差异。"
        )
    return LensPricePreview(
        model=body.model,
        version=version,
        current=ratio,
        suggested=proposed,
        samples=row.samples,
        bill=total,
        cost=cost,
        missing=row.missing,
        detail=detail,
    )


@router.post("/pricing/preview")
async def compute(
    body: LensPriceBasis,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> LensPricePreview:
    await require(request, session, principal, None, "price_book", "read")
    result = await preview(request, session, body)
    await _log(session, actor, "price_preview", body.model, samples=result.samples)
    return result


@router.post("/pricing", status_code=201)
async def submit(
    body: LensPriceApply,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> UUID:
    await require(request, session, principal, None, "price_book", "read")
    await require(
        request, session, principal, None, *price_book.PRICE_BOOK_PUBLISH.submit_permission
    )
    await price_book.lock_tiers(session, publishing=False)
    proposal = await preview(request, session, body.basis)
    if proposal != body.preview or not proposal.suggested:
        raise HTTPException(409, "样本或价目已变化，请重新测算")
    current = await price_book.latest(session)
    if not current or current.version != proposal.version:
        raise HTTPException(409, "价目已更新，请重新测算")
    content: dict[str, Any] = copy.deepcopy(current.content)
    content["models"][proposal.model]["ratio_ppm"] = proposal.suggested
    try:
        payload = approvals.parse_payload(price_book.PRICE_BOOK_PUBLISH, {"content": content})
        item = await approvals.submit(
            session,
            actor,
            price_book.PRICE_BOOK_PUBLISH,
            price_book.TARGET_ID,
            payload,
            f"成本异常 · {proposal.model} · {proposal.samples} 条 · {body.reason}",
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.execute(
        text("""
       INSERT INTO lens_price(approval_id,evidence) VALUES(:id,CAST(:evidence AS jsonb))
    """),
        {"id": item.id, "evidence": body.model_dump_json()},
    )
    await audit.append(
        session,
        actor,
        "lens.pricing",
        "approval",
        str(item.id),
        after={"signal": body.basis.fingerprint, "version": proposal.version},
        note=body.reason,
    )
    await session.commit()
    return item.id


@router.get("/pricing")
async def records(
    request: Request, session: SessionDep, principal: PrincipalDep, actor: ActorDep
) -> list[LensPriceRecord]:
    await require(request, session, principal, None, "price_book", "read")
    rows = await session.execute(
        text("""
        SELECT p.*,a.status FROM lens_price p JOIN approval a ON a.id=p.approval_id
        ORDER BY p.created_at DESC LIMIT 30
    """)
    )
    result = [LensPriceRecord.model_validate(r) for r in rows.mappings()]
    await _log(session, actor, "price_history", count=len(result))
    return result
