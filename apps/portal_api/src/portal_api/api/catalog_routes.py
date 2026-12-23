"""前端运行时配置、模型广场与运营维护的模型展示信息、客户组织的调用明细。"""

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import Select, String, cast, func, select, text

from gw_contracts.litellm_admin import LiteLLMAdminError
from gw_domain.price_book import DEFAULT_TIER
from portal_api import audit, bundle_report, catalog, catalog_release, customer, internal_models
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import (
    MarketplaceOut,
    ModelListingIn,
    ModelListingOut,
    UsageDebit,
    UsageRecordOut,
    WebConfigOut,
)
from portal_api.authz import ORG_READ, member_of
from portal_api.models import ApiToken, Channel, ModelListing, UsageRecord
from portal_api.product_access import effective_models

router = APIRouter(prefix="/api/v1")

# 能看到组织全部令牌与调用明细的角色；其余成员只看自己的令牌
_ORG_WIDE = frozenset({"platform_admin", "operations", "finance", "auditor", "org_admin"})


@router.get("/web-config", response_model=WebConfigOut)
async def web_config(request: Request) -> WebConfigOut:
    """公开：前端在登录前读取。"""
    settings = request.app.state.settings
    return WebConfigOut(
        client_id=settings.web_client_id,
        report_timezone=settings.report_timezone,
        staff_issuer=settings.oidc_issuer,
        recovery_issuer=settings.recovery_issuer or None,
        customer_issuer=settings.oidc_customer_issuer or None,
        gateway_simulated=settings.simulated_gateway,
        gateway_base_url=settings.public_gateway_url or None,
        internal_control_enabled=settings.internal_control_enabled,
        payment_channels=sorted(str(c) for c in getattr(request.app.state, "payment_gateways", {})),
    )


async def _deployments(request: Request, session: SessionDep) -> set[tuple[str, str]] | None:
    if not session.info.get("real_gateway"):
        return None
    try:
        rows = await request.app.state.litellm.list_deployments()
        return {(str(row["model_info"]["id"]), str(row["model_name"])) for row in rows}
    except (LiteLLMAdminError, TypeError, KeyError, ValueError) as exc:
        raise HTTPException(503, "当前无法核验网关部署，请稍后重试") from exc


@router.get("/marketplace", response_model=MarketplaceOut)
async def public_marketplace(request: Request, session: SessionDep) -> MarketplaceOut:
    """公开：标准价格等级下的模型与售价。"""
    return await catalog.marketplace(
        session, DEFAULT_TIER, deployed=await _deployments(request, session)
    )


@router.get("/customer-orgs/{org_id}/marketplace", response_model=MarketplaceOut)
async def org_marketplace(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> MarketplaceOut:
    """该组织实际适用的售价：本组织的价格等级，有专属价的模型用专属价。"""
    org = await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "read")
    me = await member_of(session, principal)
    scope = await effective_models(session, org_id, me.id if me else None)
    market = await catalog.marketplace(
        session, org.price_tier, org_id, deployed=await _deployments(request, session)
    )
    if scope is not None:
        market.models = [p for p in market.models if p.model in scope]
    return market


@router.get("/catalog/bundle-report")
async def bundle_accounting(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> bundle_report.BundleReport:
    await require(request, session, principal, None, "catalog", "read")
    await require(request, session, principal, None, "price_book", "read")
    return await bundle_report.report(session)


@router.post("/catalog/bundle-quote")
async def bundle_quote(
    body: bundle_report.Estimate, request: Request, session: SessionDep, principal: PrincipalDep
) -> bundle_report.EstimateResult:
    await require(request, session, principal, None, "catalog", "read")
    await require(request, session, principal, None, "price_book", "read")
    return bundle_report.quote(body)


@router.get("/catalog/products")
async def product_desk(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> catalog_release.ProductDesk:
    await require(request, session, principal, None, "catalog", "read")
    board = await catalog_release.desk(session)
    scope = await internal_models.scope_for(request, session)
    if scope and await internal_models.visible(request, session, principal):
        board.lines.extend(await scope.products(session))
    return board


@router.post("/catalog/products")
async def revise_product(
    body: catalog_release.ProductChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> catalog_release.ProductLine:
    await require(request, session, principal, None, "catalog", "manage")
    return await catalog_release.change(session, actor, body)


@router.get("/model-listings", response_model=list[ModelListingOut])
async def list_listings(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ModelListing]:
    await require(request, session, principal, None, "catalog", "read")
    query = select(ModelListing).order_by(ModelListing.sort_order, ModelListing.model)
    if not await internal_models.visible(request, session, principal):
        private = select(Channel.model).where(Channel.personal_connection_id.is_not(None))
        query = query.where(ModelListing.model.not_in(private))
    return list((await session.scalars(query)).all())


@router.put("/model-listings/{model:path}", response_model=ModelListingOut)
async def put_listing(
    model: str,
    body: ModelListingIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ModelListing:
    await require(request, session, principal, None, "catalog", "manage")
    if not 0 < len(model) <= 200:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid model name")
    scope = await internal_models.scope_for(request, session)
    if not scope and await session.scalar(
        select(Channel.id).where(
            Channel.model == model, Channel.personal_connection_id.is_not(None)
        )
    ):
        raise HTTPException(403, "个人套餐已关闭")
    if scope and model in scope.models:
        await internal_models.authorize_write(request, session, principal)
        scope.check_owner(model[4:], principal.subject)
        await scope.release(session, actor, model, body, request)
    listing = await save_listing(session, actor, model, body)
    await session.commit()
    await session.refresh(listing)
    return listing


async def save_listing(
    session: SessionDep, actor: ActorDep, model: str, body: ModelListingIn
) -> ModelListing:
    listing = await session.get(ModelListing, model, with_for_update=True)
    before = _listing_state(listing) if listing else None
    if listing is None:
        listing = ModelListing(model=model)
        session.add(listing)
    for name, value in body.model_dump().items():
        setattr(listing, name, value)
    listing.updated_by = actor.subject
    listing.updated_at = datetime.now().astimezone()
    await audit.append(
        session,
        actor,
        "model_listing.set",
        "model_listing",
        model,
        before=before,
        after=_listing_state(listing),
    )
    return listing


def _listing_state(listing: ModelListing) -> dict[str, object]:
    return {
        "display_name": listing.display_name,
        "vendor": listing.vendor,
        "description": listing.description,
        "context_tokens": listing.context_tokens,
        "capabilities": list(listing.capabilities or []),
        "hidden": listing.hidden,
        "sort_order": listing.sort_order,
    }


class EnvironmentSpend(BaseModel):
    environment: str
    calls: int
    bill_micros: int


async def _visible_usage(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    token_id: uuid.UUID | None,
    observed_at: datetime | None,
    call_id: str | None,
) -> Select[tuple[UsageRecord, str]]:
    await customer.load_org(session, org_id)
    roles = await require_org(request, session, principal, org_id, "customer_org", "read")
    query = (
        select(UsageRecord, ApiToken.portal_policy["environment"].astext.label("environment"))
        .outerjoin(
            ApiToken,
            (cast(ApiToken.id, String) == UsageRecord.token_id)
            & (ApiToken.customer_org_id == org_id),
        )
        .where(UsageRecord.customer_org_id == org_id)
    )
    if call_id is not None:
        query = query.where(UsageRecord.call_id == call_id)
    if not (roles & _ORG_WIDE or ORG_READ in roles):
        me = await member_of(session, principal)
        if not me:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "当前账号未加入该组织")
        query = query.where(ApiToken.member_id == me.id)
    if token_id is not None:
        query = query.where(UsageRecord.token_id == str(token_id))
    if observed_at is not None:
        query = query.where(
            UsageRecord.occurred_at > observed_at - timedelta(hours=24),
            UsageRecord.occurred_at <= observed_at,
        )
    return query


@router.get("/customer-orgs/{org_id}/usage-by-environment")
async def usage_by_environment(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    token_id: uuid.UUID | None = None,
    observed_at: AwareDatetime | None = None,
    call_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
) -> list[EnvironmentSpend]:
    """在授权范围内按签发环境汇总全部留存明细，共享组织钱包。"""
    rows = (
        await _visible_usage(org_id, request, session, principal, token_id, observed_at, call_id)
    ).subquery()
    env = func.coalesce(rows.c.environment, "unknown")
    totals = await session.execute(
        select(env, func.count(), func.sum(rows.c.bill_micros)).group_by(env).order_by(env)
    )
    return [
        EnvironmentSpend(environment=e, calls=n, bill_micros=int(amount)) for e, n, amount in totals
    ]


@router.get("/customer-orgs/{org_id}/usage-records", response_model=list[UsageRecordOut])
async def usage_records(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    token_id: uuid.UUID | None = None,
    observed_at: AwareDatetime | None = None,
    call_id: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    environment: Literal["test", "prod", "unknown"] | None = None,
    before_id: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[UsageRecordOut]:
    """调用明细（近 90 天），按时间倒序；before_id 翻页。成员只能看自己的令牌。"""
    query = (
        (await _visible_usage(org_id, request, session, principal, token_id, observed_at, call_id))
        .add_columns(Channel.model_kind)
        .outerjoin(
            Channel, (UsageRecord.channel_id == Channel.name) & (UsageRecord.model == Channel.model)
        )
    )
    if environment:
        query = query.where(
            func.coalesce(ApiToken.portal_policy["environment"].astext, "unknown") == environment
        )
    if before_id is not None:
        query = query.where(UsageRecord.id < before_id)
    page = (await session.execute(query.order_by(UsageRecord.id.desc()).limit(limit))).all()
    keys = [record.settle_key for record, _, _ in page if (record.point_quote or {}).get("wallet")]
    debits: dict[str, UsageDebit] = {}
    if keys:
        rows = await session.execute(
            text("""
            SELECT key,points::text AS points,requests,tokens FROM point_usage_debit
            WHERE org=:org AND key=ANY(CAST(:keys AS text[]))
        """),
            {"org": org_id, "keys": keys},
        )
        debits = {r.key: UsageDebit.model_validate(r._mapping) for r in rows}
    return [
        UsageRecordOut.model_validate(record).model_copy(
            update={
                "model_kind": kind,
                "environment": env,
                "wallet_debit": debits.get(record.settle_key),
            }
        )
        for record, env, kind in page
    ]
