"""客户组织 API（方案 5.1、7.1）：注册、开户、成员、价格等级、令牌，以及合规持有的开户开关。"""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from gw_contracts.litellm_admin import LiteLLMAdminError
from gw_domain.catalog import ChannelRuleError, check_token_models
from gw_domain.price_book import PriceBook
from portal_api import audit, behavior, customer, token_issue
from portal_api.api.deps import (
    ActorDep,
    LiteLLMDep,
    PrincipalDep,
    SessionDep,
    require,
    require_org,
)
from portal_api.api.schemas import (
    CustomerOrgOut,
    CustomerTokenIn,
    CustomerTokenOut,
    IssuedCustomerTokenOut,
    MemberIn,
    MemberOut,
    NoteIn,
    OnboardingIn,
    OnboardingOut,
    PriceTierIn,
    SignupIn,
)
from portal_api.auth import CUSTOMER_REALM
from portal_api.authz import ORG_READ, member_of
from portal_api.models import (
    ApiToken,
    CustomerOrg,
    CustomerOrgStatus,
    Member,
    MemberRole,
    MemberStatus,
)
from portal_api.price_book import latest, lock_tiers
from portal_api.projection import project_customer_org

router = APIRouter(prefix="/api/v1")


# ---- 开户开关（合规） ----


@router.get("/onboarding", response_model=OnboardingOut)
async def get_onboarding(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> OnboardingOut:
    await require(request, session, principal, None, "onboarding", "read")
    return OnboardingOut(
        enabled=await customer.onboarding_enabled(
            session, request.app.state.settings.content_retention_months
        )
    )


@router.put("/onboarding", response_model=OnboardingOut)
async def set_onboarding(
    body: OnboardingIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> OnboardingOut:
    await require(request, session, principal, None, "onboarding", "manage")
    flag = await customer.set_onboarding(
        session,
        actor,
        body.enabled,
        body.note,
        request.app.state.settings.content_retention_months,
    )
    await session.commit()
    return OnboardingOut(enabled=flag.enabled)


@router.post("/human-check/{action}")
async def human_check(
    action: behavior.Action, actor: ActorDep, principal: PrincipalDep, session: SessionDep
) -> behavior.Question:
    if principal.realm != CUSTOMER_REALM:
        raise HTTPException(403, "仅客户可申请核验")
    return await behavior.issue(session, actor, action)


# ---- 客户组织 ----


@router.post("/customer-orgs", response_model=CustomerOrgOut, status_code=status.HTTP_201_CREATED)
async def signup(
    body: SignupIn, request: Request, session: SessionDep, principal: PrincipalDep, actor: ActorDep
) -> CustomerOrg:
    """customer realm 账号自助注册：建客户组织（待开户）并成为其管理员。"""
    if principal.realm != CUSTOMER_REALM:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only customer accounts can sign up")
    await behavior.guard(request, actor, "signup")
    org = CustomerOrg(id=uuid.uuid4(), name=body.org_name)
    member = Member(
        id=uuid.uuid4(),
        customer_org_id=org.id,
        idp_subject=principal.subject,
        display_name=body.display_name,
        role=MemberRole.ORG_ADMIN,
        email=principal.email,
    )
    session.add(org)
    await session.flush()
    session.add(member)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "account already belongs to an org") from exc
    await audit.append(
        session,
        actor,
        "customer_org.signup",
        "customer_org",
        str(org.id),
        after=customer.org_state(org),
    )
    await audit.append(
        session,
        actor,
        "member.create",
        "member",
        str(member.id),
        after=customer.member_state(member),
    )
    await session.commit()
    return org


@router.get("/customer-orgs", response_model=list[CustomerOrgOut])
async def list_orgs(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[CustomerOrg]:
    await require(request, session, principal, None, "customer_org", "read")
    return list(
        (
            await session.scalars(select(CustomerOrg).order_by(CustomerOrg.created_at).limit(500))
        ).all()
    )


@router.get("/customer-orgs/{org_id}", response_model=CustomerOrgOut)
async def get_org(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> CustomerOrg:
    org = await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "read")
    return org


@router.post("/customer-orgs/{org_id}/open", response_model=CustomerOrgOut)
async def open_org(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> CustomerOrg:
    await require(request, session, principal, None, "customer_org", "open")
    try:
        org = await customer.open_org(
            session,
            litellm,
            actor,
            org_id,
            retention_months=request.app.state.settings.content_retention_months,
        )
    except LiteLLMAdminError as exc:
        raise token_issue.upstream_error(exc) from exc
    await session.commit()
    return org


@router.put("/customer-orgs/{org_id}/price-tier", response_model=CustomerOrgOut)
async def set_price_tier(
    org_id: uuid.UUID,
    body: PriceTierIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> CustomerOrg:
    await require(request, session, principal, None, "customer_org", "set_tier")
    await lock_tiers(session, publishing=False)
    book = await latest(session)
    if book is None or body.tier not in PriceBook.parse(book.content).tiers:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "tier is not in the price book")
    org = await customer.load_org(session, org_id, lock=True)
    before = customer.org_state(org)
    org.price_tier = body.tier
    if org.litellm_team_id is not None:
        try:
            await project_customer_org(litellm, org)
        except LiteLLMAdminError as exc:
            raise token_issue.upstream_error(exc) from exc
    await audit.append(
        session,
        actor,
        "customer_org.set_price_tier",
        "customer_org",
        str(org.id),
        before=before,
        after=customer.org_state(org),
        note=body.note,
    )
    await session.commit()
    return org


# ---- 成员 ----


@router.post(
    "/customer-orgs/{org_id}/members", response_model=MemberOut, status_code=status.HTTP_201_CREATED
)
async def add_member(
    org_id: uuid.UUID,
    body: MemberIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Member:
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "member", "manage")
    member = Member(
        id=uuid.uuid4(),
        customer_org_id=org_id,
        idp_subject=body.idp_subject,
        display_name=body.display_name,
        role=MemberRole(body.role),
    )
    session.add(member)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "account already belongs to an org") from exc
    await audit.append(
        session,
        actor,
        "member.create",
        "member",
        str(member.id),
        after=customer.member_state(member),
    )
    await session.commit()
    return member


@router.get("/customer-orgs/{org_id}/members", response_model=list[MemberOut])
async def list_members(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[Member]:
    await customer.load_org(session, org_id)
    await require_org(request, session, principal, org_id, "customer_org", "read")
    return list(
        (
            await session.scalars(
                select(Member).where(Member.customer_org_id == org_id).order_by(Member.created_at)
            )
        ).all()
    )


@router.post("/customer-orgs/{org_id}/members/{member_id}/disable", response_model=MemberOut)
async def disable_member(
    org_id: uuid.UUID,
    member_id: uuid.UUID,
    body: NoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> Member:
    await require_org(request, session, principal, org_id, "member", "manage")
    target = await session.get(Member, member_id)
    if target is None or target.customer_org_id != org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "member not found")
    try:
        member = await customer.disable_member(
            session, litellm, actor, member_id, body.note, request.app.state.settings
        )
    except LiteLLMAdminError as exc:
        raise token_issue.upstream_error(exc) from exc
    await session.commit()
    return member


# ---- 令牌 ----


@router.post(
    "/customer-orgs/{org_id}/tokens",
    response_model=IssuedCustomerTokenOut,
    status_code=status.HTTP_201_CREATED,
)
async def issue_token(
    org_id: uuid.UUID,
    body: CustomerTokenIn,
    response: Response,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> IssuedCustomerTokenOut:
    await customer.load_org(session, org_id)
    try:
        check_token_models(body.models, customer=True, experiment_access=False)  # ADR-0018
    except ChannelRuleError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    me = await member_of(session, principal)
    for_self = body.member_id is None or (me is not None and body.member_id == me.id)
    if for_self:
        await require_org(request, session, principal, org_id, "token", "issue_own")
        if me is None or me.customer_org_id != org_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "not a member of this org")
        holder_id = me.id
    else:
        await require_org(request, session, principal, org_id, "token", "manage")
        assert body.member_id is not None
        holder_id = body.member_id

    # 持客户组织与成员的共享行锁复核后再落 pending：停用成员、冻结或关闭客户组织都持排他锁，
    # 与签发串行（见 token_issue）
    org = await customer.load_org(session, org_id, share=True)
    if org.status != CustomerOrgStatus.ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"customer org is {org.status}")
    holder = await session.get(
        Member, holder_id, with_for_update={"read": True}, populate_existing=True
    )
    if holder is None or holder.customer_org_id != org_id or holder.status != MemberStatus.ACTIVE:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "member not found in org")

    token = ApiToken(
        id=uuid.uuid4(),
        customer_org_id=org_id,
        member_id=holder_id,
        alias=body.alias,
        models=body.models,
        allowed_cidrs=body.allowed_cidrs,
        expires_at=datetime.now(UTC) + timedelta(minutes=body.ttl_minutes)
        if body.ttl_minutes
        else body.expires_at,
        portal_policy=body.metadata(),
    )
    issued = await token_issue.issue(
        session,
        litellm,
        actor,
        token,
        daily_fuse_micros=request.app.state.settings.customer_key_daily_fuse_micros,
    )
    response.headers["Cache-Control"] = "no-store"
    return IssuedCustomerTokenOut(
        **CustomerTokenOut.model_validate(issued.token).model_dump(), key=issued.plaintext
    )


@router.get("/customer-orgs/{org_id}/tokens", response_model=list[CustomerTokenOut])
async def list_tokens(
    org_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ApiToken]:
    await customer.load_org(session, org_id)
    roles = await require_org(request, session, principal, org_id, "customer_org", "read")
    query = select(ApiToken).where(ApiToken.customer_org_id == org_id)
    # 员工侧自定义角色持有「查看客户组织」也算组织级可见（ADR-0022）
    if not (roles & {"platform_admin", "operations", "auditor", "org_admin"} or ORG_READ in roles):
        me = await member_of(session, principal)
        query = query.where(ApiToken.member_id == (me.id if me else None))
    return list((await session.scalars(query.order_by(ApiToken.created_at))).all())
