"""套餐与令牌限额 API（方案 5.7）。发布走通用审批（/api/v1/approvals/{id}/approve）。"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException, Request, status
from sqlalchemy import select

from gw_domain.plans import PlanError, TokenLimits
from portal_api import approvals, customer, plans
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import (
    ApprovalOut,
    BucketOut,
    CustomerTokenOut,
    NoteIn,
    PlanOut,
    PlanPurchaseIn,
    PlanRequestIn,
    PlanSubscriptionOut,
    TokenLimitsIn,
)
from portal_api.models import ApiToken, Approval, EntitlementBucket, Plan, PlanSubscription

router = APIRouter(prefix="/api/v1")


@router.post(
    "/plans/publish-requests", response_model=ApprovalOut, status_code=status.HTTP_201_CREATED
)
async def request_publish(
    body: PlanRequestIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *plans.PLAN_PUBLISH.submit_permission)
    try:
        payload = approvals.parse_payload(plans.PLAN_PUBLISH, {"plan": body.plan})
        assert isinstance(payload, plans.PlanPublish)
        approval = await approvals.submit(
            session, actor, plans.PLAN_PUBLISH, str(payload.plan["code"]), payload, body.reason
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()
    return approval


@router.get("/plans", response_model=list[PlanOut])
async def list_plans(
    session: SessionDep, principal: PrincipalDep, include_retired: bool = False
) -> list[Plan]:
    """在售套餐（任何已登录主体可看，供模型广场与购买）；include_retired 仅对平台角色有意义。"""
    query = select(Plan).order_by(Plan.created_at)
    if not include_retired or principal.realm != "staff":
        query = query.where(Plan.status == "active")
    return list((await session.scalars(query)).all())


@router.post("/plans/{code}/retire", response_model=PlanOut)
async def retire_plan(
    code: str,
    body: NoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Plan:
    await require(request, session, principal, None, "plan", "retire")
    plan = await plans.retire(session, actor, code, body.note)
    await session.commit()
    return plan


async def _subscription_out(
    session: SessionDep, sub: PlanSubscription, plan: Plan
) -> PlanSubscriptionOut:
    buckets = (
        await session.scalars(
            select(EntitlementBucket)
            .where(EntitlementBucket.subscription_id == sub.id)
            .order_by(EntitlementBucket.position)
        )
    ).all()
    return PlanSubscriptionOut(
        id=sub.id,
        plan_code=plan.code,
        plan_name=plan.name,
        price_micros=sub.price_micros,
        starts_at=sub.starts_at,
        expires_at=sub.expires_at,
        buckets=[BucketOut.model_validate(b) for b in buckets],
    )


@router.post(
    "/customer-orgs/{org_id}/plan-subscriptions",
    response_model=PlanSubscriptionOut,
    status_code=status.HTTP_201_CREATED,
)
async def purchase_plan(
    org_id: uuid.UUID,
    body: PlanPurchaseIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[!-~]+$"
    ),
) -> PlanSubscriptionOut:
    """同组织同操作号重放返回原订阅，改用其他套餐返回 409；旧客户端省略时每次独立购买。"""
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "plan", "purchase")
    sub, plan = await plans.purchase(
        session, actor, org_id, body.plan_code, purchase_key=idempotency_key
    )
    out = await _subscription_out(session, sub, plan)
    await session.commit()
    return out


@router.get("/customer-orgs/{org_id}/plan-subscriptions", response_model=list[PlanSubscriptionOut])
async def list_subscriptions(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    include_expired: bool = False,
) -> list[PlanSubscriptionOut]:
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "read")
    query = (
        select(PlanSubscription, Plan)
        .join(Plan, Plan.id == PlanSubscription.plan_id)
        .where(PlanSubscription.customer_org_id == org_id)
        .order_by(PlanSubscription.expires_at)
    )
    if not include_expired:
        query = query.where(PlanSubscription.expires_at > datetime.now(UTC))
    rows = (await session.execute(query)).all()
    return [await _subscription_out(session, sub, plan) for sub, plan in rows]


@router.put("/customer-orgs/{org_id}/tokens/{token_id}/limits", response_model=CustomerTokenOut)
async def set_token_limits(
    org_id: uuid.UUID,
    token_id: uuid.UUID,
    body: TokenLimitsIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ApiToken:
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "token", "set_limits")
    try:
        limits = TokenLimits(body.daily_micros, body.monthly_micros, body.total_micros)
    except PlanError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    token = await plans.set_token_limits(session, actor, org_id, token_id, limits, body.note)
    await session.commit()
    return token
