"""价目表 API（方案 5.6）：提交发布申请、查看已发布版本、按版本试算。

发布走通用审批（/api/v1/approvals/{id}/approve）；批准后生成新的不可变版本。
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select, text

from gw_domain.plans import BILLING_TZ
from gw_domain.price_book import PriceBook, PriceBookError
from gw_domain.pricing import Usage, compute_amount
from portal_api import approvals, audit, calibration, point_replay
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.schemas import (
    ApprovalOut,
    PriceBookOut,
    PriceBookRequestIn,
    PriceBookVersionOut,
    QuoteIn,
    QuoteOut,
)
from portal_api.models import Approval, PriceBookVersion
from portal_api.price_book import PRICE_BOOK_PUBLISH, TARGET_ID, PriceBookPublish, latest

router = APIRouter(prefix="/api/v1")


@router.post("/price-books/impact")
async def draft_impact(
    body: PriceBookPublish, request: Request, session: SessionDep, principal: PrincipalDep
) -> point_replay.Replay:
    """对当前价目草稿按组织回放，不生成审批、价目版本或账本记录。"""
    await require(request, session, principal, None, *PRICE_BOOK_PUBLISH.submit_permission)
    await require(request, session, principal, None, "ledger", "read")
    current = await latest(session)
    if not current or not body.release or body.release.base != current.version:
        raise HTTPException(409, "价目底稿已变化，请刷新后重新试算")
    if body.release.orgs:
        await require(request, session, principal, None, "customer_org", "read")
    return await point_replay.replay(
        session, current, draft=PriceBook.parse(body.content), orgs=tuple(body.release.orgs)
    )


@router.post(
    "/price-books/publish-requests", response_model=ApprovalOut, status_code=status.HTTP_201_CREATED
)
async def request_publish(
    body: PriceBookRequestIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *PRICE_BOOK_PUBLISH.submit_permission)
    try:
        payload = approvals.parse_payload(PRICE_BOOK_PUBLISH, body.model_dump(exclude={"reason"}))
        approval = await approvals.submit(
            session, actor, PRICE_BOOK_PUBLISH, TARGET_ID, payload, body.reason
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()
    return approval


@router.get("/price-books", response_model=list[PriceBookVersionOut])
async def list_versions(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[PriceBookVersionOut]:
    await require(request, session, principal, None, "price_book", "read")
    active = await latest(session)
    return [
        PriceBookVersionOut.model_validate(row).model_copy(
            update={"active": active is not None and row.version == active.version}
        )
        for row in (
            await session.scalars(
                select(PriceBookVersion).order_by(PriceBookVersion.version.desc()).limit(500)
            )
        ).all()
    ]


async def _version(
    request: Request, session: SessionDep, principal: PrincipalDep, version: str
) -> PriceBookVersion:
    await require(request, session, principal, None, "price_book", "read")
    if version == "current":
        book = await latest(session)
    elif version.isdigit():
        book = await session.get(PriceBookVersion, int(version))
    else:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "version must be a number")
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "price book version not found")
    return book


class ReleaseState(BaseModel):
    version: int
    active: int
    base: int | None
    orgs: list[uuid.UUID]
    starts: datetime | None
    ends: datetime | None
    rate: int
    rate_version: int


@router.get("/price-books/release/state")
async def release_state(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> ReleaseState | None:
    await require(request, session, principal, None, "price_book", "read")
    active = await latest(session)
    if not active:
        return None
    row = (
        (
            await session.execute(
                text("""
        SELECT b.version,r.base,coalesce(r.orgs,'{}') orgs,r.starts,r.ends,
                fx.id rate_version,fx.rate
        FROM price_book b LEFT JOIN price_release r USING(version)
        JOIN LATERAL (SELECT id,rate FROM point_rate WHERE since_version<=b.version
             ORDER BY since_version DESC LIMIT 1) fx ON true
        ORDER BY b.version DESC LIMIT 1
    """)
            )
        )
        .mappings()
        .one()
    )
    return ReleaseState(active=active.version, **row)


@router.get("/price-books/{version}", response_model=PriceBookOut)
async def get_version(
    version: str, request: Request, session: SessionDep, principal: PrincipalDep
) -> PriceBookVersion:
    """version 为版本号或 current。"""
    return await _version(request, session, principal, version)


@router.post(
    "/price-books/{version}/quote", response_model=QuoteOut, response_model_exclude_unset=True
)
async def quote(
    version: str,
    body: QuoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    include_points: bool = False,
) -> QuoteOut:
    """试算：财务核对金标准账单、双周校准时对比新旧版本，用的就是结算同一套计算。"""
    book_row = await _version(request, session, principal, version)
    if version == "current" and body.customer_org_id:
        try:
            org_id = uuid.UUID(body.customer_org_id)
        except ValueError:
            pass
        else:
            book_row = await latest(session, org_id) or book_row
    book = PriceBook.parse(book_row.content)
    usage = Usage(**body.usage.model_dump())
    sell = cost = None
    if body.model is not None:
        rule = book.sell_rule(body.model, body.tier, body.customer_org_id)
        if rule is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "model or tier is not priced")
        if await session.scalar(
            text(
                "SELECT 1 FROM bundle_manifest WHERE model=:model "
                "AND config->>'audience'<>'preview'"
            ),
            {"model": body.model},
        ):
            if not rule.per_request:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "该版本缺少组合按次价")
            # 未指定阶段的公开试算按全量成功估算，部分产出可在上架页单独试算。
            sell = rule.per_request if body.succeeded else 0
        else:
            sell = book.billing.amount(rule, usage, body.succeeded)
    if body.channel is not None:
        cost_rule = book.cost_rule(body.channel)
        if cost_rule is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "channel is not priced")
        cost = compute_amount(cost_rule, usage)
    result = QuoteOut(version=book_row.version, sell_micros=sell, cost_micros=cost)
    if include_points and sell is not None:
        result.points = book.points.convert(
            sell,
            model=body.model or "",
            channel=body.channel or "",
            group=body.tier,
            at=body.started_at or datetime.now(BILLING_TZ),
            tokens=usage.total_tokens,
        )
    return result


@router.get("/price-books/{version}/points-replay")
async def points_replay(
    version: str, request: Request, session: SessionDep, principal: PrincipalDep, actor: ActorDep
) -> point_replay.Replay:
    row = await _version(request, session, principal, version)
    await require(request, session, principal, None, "ledger", "read")
    result = await point_replay.replay(session, row)
    await audit.append(
        session,
        actor,
        "price_book.points_replay",
        "price_book",
        str(row.version),
        after=result.model_dump(mode="json"),
    )
    await session.commit()
    return result


@router.get("/price-books/{version}/calibration")
async def previous_calibration(
    version: str, request: Request, session: SessionDep, principal: PrincipalDep
) -> calibration.Summary | None:
    book = await _version(request, session, principal, version)
    return await calibration.last_check(session, book.version)


@router.post("/price-books/{version}/calibration")
async def calibrate(
    version: str,
    body: calibration.Snapshot,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> calibration.Report:
    book = await _version(request, session, principal, version)
    await require(request, session, principal, None, *PRICE_BOOK_PUBLISH.submit_permission)
    try:
        report = calibration.compare(
            PriceBook.parse(book.content), book.version, body, datetime.now(BILLING_TZ)
        )
    except PriceBookError as exc:
        raise HTTPException(422, str(exc)) from exc
    await audit.append(
        session,
        actor,
        calibration.ACTION,
        "price_book",
        str(book.version),
        after=report.model_dump(mode="json", exclude={"differences"}),
    )
    await session.commit()
    return report
