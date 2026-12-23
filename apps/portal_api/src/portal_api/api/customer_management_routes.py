"""P-27 客户管理。所有目录与预算变更和审计一同提交。"""

from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from redis.exceptions import RedisError
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from gw_contracts import valkey
from gw_contracts.customer_management import ISOLATION, PENDING, RECEIPTS, Isolation
from gw_contracts.downstream import READY_KEY, CustomerDelivery
from gw_contracts.litellm_admin import LiteLLMAdminError
from portal_api import audit, catalog, customer, token_issue
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.customer_management import (
    BudgetEdit,
    BudgetRevision,
    CustomerUsageLine,
    FollowUp,
    GroupEdit,
    ManagedGroup,
    ManagedMember,
    ManagedMemberCreate,
    ManagedMemberEdit,
    ManagedOrganization,
    ManagementAudit,
    ManagementDetail,
    ManagementEvents,
    ManagementNote,
    OrganizationCreate,
    OrganizationEdit,
    ProductEdit,
    ProductOption,
    ProductPack,
    ProductScope,
    SpendFilter,
    TeamFeed,
    customer_usage,
    get_member,
    protect_admin,
    revision,
    usage_csv,
)
from portal_api.models import (
    ApiToken,
    AuditLog,
    CustomerBudgetVersion,
    CustomerOrg,
    CustomerOrgStatus,
    CustomerTeam,
    LedgerAccount,
    Member,
    MemberRole,
    MemberStatus,
    PlanSubscription,
    ProductAccess,
    TokenStatus,
)
from portal_api.offboarding import revoke_all_tokens
from portal_api.projection import project_customer_org


async def read(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "customer_org", "read")


async def manage(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    await require(request, session, principal, None, "customer_org", "open")


async def admin(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    await require(request, session, principal, None, "member", "manage")


async def finance(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    await require(request, session, principal, None, "credit", "approve")


async def report(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    await require(request, session, principal, None, "ledger", "read")


router = APIRouter(prefix="/api/v1/customer-management", dependencies=[Depends(read)])
EDIT = [Depends(manage)]
ADMIN = [*EDIT, Depends(admin)]
BUDGET = [Depends(finance)]


async def _lock(session: SessionDep, org_id: UUID) -> CustomerOrg:
    org = await customer.load_org(session, org_id, lock=True)
    if org.status == CustomerOrgStatus.CLOSED:
        raise HTTPException(409, "组织已关闭")
    return org


async def _save(session: SessionDep) -> None:
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(409, "组织别名、团队编号、成员标识、登录账号或操作号已被使用") from exc


async def _record(
    session: SessionDep,
    actor: ActorDep,
    org_id: UUID,
    operation: str,
    note: str,
    after: dict[str, Any],
    before: dict[str, Any] | None = None,
) -> None:
    await _save(session)
    await audit.append(
        session,
        actor,
        f"customer_management.{operation}",
        "customer_org",
        str(org_id),
        note=note,
        before=before,
        after=after,
    )
    await session.commit()


def _view(org: CustomerOrg) -> ManagedOrganization:
    return ManagedOrganization.model_validate(org, from_attributes=True)


@router.get("")
async def organizations(
    session: SessionDep, search: str = Query("", max_length=100), page: int = Query(1, ge=1)
) -> list[ManagedOrganization]:
    query = select(CustomerOrg)
    if search.strip():
        q = search.strip()
        query = query.where(
            CustomerOrg.name.icontains(q, autoescape=True)
            | CustomerOrg.attribution_alias.icontains(q, autoescape=True)
        )
    query = query.order_by(CustomerOrg.created_at.desc(), CustomerOrg.id).offset((page - 1) * 50)
    return [_view(org) for org in await session.scalars(query.limit(50))]


@router.get("/events")
async def events(request: Request) -> ManagementEvents:
    settings = request.app.state.settings
    try:
        async with valkey.connect(settings.gateway_valkey_url or settings.valkey_url) as client:
            return ManagementEvents(
                signer_online=bool(await client.get(READY_KEY)),
                pending=await client.zcard(PENDING),
                isolation=[
                    Isolation.model_validate_json(v) for v in await client.lrange(ISOLATION, 0, 999)
                ],
                deliveries=[
                    CustomerDelivery.model_validate_json(v)
                    for v in await client.lrange(RECEIPTS, 0, 99)
                ],
            )
    except (RedisError, ValueError) as exc:
        raise HTTPException(503, "网关暂不可用，无法获取归因与通知记录") from exc


@router.get("/{org_id}")
async def details(session: SessionDep, org_id: UUID) -> ManagementDetail:
    org = await customer.load_org(session, org_id)
    keys = dict(
        (
            await session.execute(
                select(ApiToken.member_id, func.count())
                .where(
                    ApiToken.customer_org_id == org_id,
                    ApiToken.status == TokenStatus.ACTIVE,
                    ApiToken.expires_at.is_(None) | (ApiToken.expires_at > func.now()),
                )
                .group_by(ApiToken.member_id)
            )
        ).all()
    )
    members = await session.scalars(
        select(Member)
        .where(Member.customer_org_id == org_id)
        .order_by(Member.created_at, Member.id)
    )
    teams = await session.scalars(
        select(CustomerTeam)
        .where(CustomerTeam.customer_org_id == org_id)
        .order_by(CustomerTeam.name)
    )
    versions = await session.scalars(
        select(CustomerBudgetVersion)
        .where(CustomerBudgetVersion.customer_org_id == org_id)
        .order_by(CustomerBudgetVersion.effective_at.desc(), CustomerBudgetVersion.version.desc())
    )
    history = await session.scalars(
        select(AuditLog)
        .where(
            AuditLog.resource_id == str(org_id),
            AuditLog.resource_type == "customer_org",
            AuditLog.action.startswith("customer_management."),
        )
        .order_by(AuditLog.id.desc())
        .limit(100)
    )
    follow = await session.scalar(
        select(AuditLog)
        .where(
            AuditLog.resource_type == "customer_org",
            AuditLog.resource_id == str(org_id),
            AuditLog.action == "customer_management.follow",
        )
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    feeds = (
        await session.execute(
            text("""SELECT team_id,stream,count(*) total,count(*) filter(where not ok) failed,
        round(avg(duration_ms)) mean_ms,max(at) last FROM team_trace_feed
        WHERE org_id=:org AND at>=now()-interval '30 days'
        GROUP BY team_id,stream ORDER BY team_id,stream"""),
            {"org": org_id},
        )
    ).mappings()
    products = await _products(session, org)
    choices = {p.model for p in products}
    packs = await session.execute(
        text("""
        SELECT name,model,models FROM point_offer
        WHERE NOT retired AND model <> '*' ORDER BY name
    """)
    )
    return ManagementDetail(
        products=products,
        packs=[
            ProductPack(name=r.name, models=r.models or [r.model])
            for r in packs
            if set(r.models or [r.model]) <= choices
        ],
        feeds=[TeamFeed.model_validate(dict(f)) for f in feeds],
        follow_up=FollowUp.model_validate({**(follow.after or {}), "note": follow.note})
        if follow
        else None,
        org=_view(org),
        members=[
            ManagedMember(
                id=m.id,
                display_name=m.display_name,
                status=m.status,
                role=m.role,
                customer_team_id=m.customer_team_id,
                attribution_alias=m.attribution_alias,
                keys=keys.get(m.id, 0),
                product_models=m.product_models,
                product_version=m.product_version,
            )
            for m in members
        ],
        teams=[ManagedGroup.model_validate(t, from_attributes=True) for t in teams],
        versions=[revision(v) for v in versions],
        history=[ManagementAudit.model_validate(a, from_attributes=True) for a in history],
    )


@router.post("", dependencies=EDIT, status_code=201)
async def create_organization(
    session: SessionDep,
    actor: ActorDep,
    body: OrganizationCreate,
) -> ManagedOrganization:
    org = CustomerOrg(
        id=uuid4(),
        name=body.name,
        attribution_alias=body.attribution_alias,
        require_attribution=body.require_attribution,
        local_traces_only=bool(body.local_traces_only),
    )
    session.add(org)
    await _save(session)
    owner = Member(
        id=uuid4(),
        customer_org_id=org.id,
        display_name=body.admin_name,
        idp_subject=body.admin_subject,
        attribution_alias=body.admin_alias,
        role=MemberRole.ORG_ADMIN,
    )
    session.add(owner)
    await _record(
        session, actor, org.id, "create", body.note, {**_view(org).model_dump(), "admin": owner.id}
    )
    return _view(org)


@router.put("/{org_id}", dependencies=EDIT)
async def edit_organization(
    org_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    body: OrganizationEdit,
    litellm: LiteLLMDep,
) -> ManagedOrganization:
    org = await _lock(session, org_id)
    before = _view(org).model_dump()
    org.name, org.attribution_alias = body.name, body.attribution_alias
    org.require_attribution = body.require_attribution
    if body.local_traces_only is not None:
        org.local_traces_only = body.local_traces_only
    await _save(session)
    if org.litellm_team_id and (
        before["name"] != org.name or before["local_traces_only"] != org.local_traces_only
    ):
        try:
            await project_customer_org(litellm, org)
        except LiteLLMAdminError as exc:
            raise token_issue.upstream_error(exc) from exc
    await _record(session, actor, org.id, "edit", body.note, _view(org).model_dump(), before)
    return _view(org)


@router.post("/{org_id}/close", dependencies=ADMIN, status_code=204)
async def close_organization(
    request: Request,
    org_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    body: ManagementNote,
    litellm: LiteLLMDep,
) -> None:
    org = await _lock(session, org_id)
    before = _view(org).model_dump()
    if (
        org.status not in {CustomerOrgStatus.ACTIVE, CustomerOrgStatus.PENDING}
        or org.credit_limit_micros
        or await session.scalar(
            select(LedgerAccount.id).where(
                LedgerAccount.customer_org_id == org_id, LedgerAccount.balance_micros != 0
            )
        )
        or await session.scalar(
            select(PlanSubscription.id).where(
                PlanSubscription.customer_org_id == org_id, PlanSubscription.expires_at > func.now()
            )
        )
    ):
        raise HTTPException(409, "请先处理组织状态、余额、授信与有效订阅")
    try:
        revoked = await revoke_all_tokens(
            session,
            litellm,
            actor,
            ApiToken.customer_org_id == org_id,
            note=body.note,
            settings=request.app.state.settings,
        )
    except LiteLLMAdminError as exc:
        raise token_issue.upstream_error(exc) from exc
    org.status = CustomerOrgStatus.CLOSED
    await _record(
        session,
        actor,
        org_id,
        "close",
        body.note,
        {"status": org.status, "revoked": len(revoked)},
        before,
    )


async def _group(session: SessionDep, org_id: UUID, team_id: UUID) -> CustomerTeam:
    team = await session.get(CustomerTeam, team_id)
    if not team or team.customer_org_id != org_id:
        raise HTTPException(404, "团队不属于本组织")
    return team


@router.post("/{org_id}/teams", dependencies=EDIT, status_code=204)
async def save_group(
    org_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    body: GroupEdit,
    team_id: UUID | None = None,
) -> None:
    await _lock(session, org_id)
    before = None
    if team_id:
        team = await _group(session, org_id, team_id)
        before = {
            "name": team.name,
            "code": team.code,
            "quality": team.quality_feed,
            "incident": team.incident_feed,
        }
    else:
        team = CustomerTeam(id=uuid4(), customer_org_id=org_id)
        session.add(team)
    team.name, team.code = body.name, body.code
    if body.quality_feed is not None and body.quality_feed != team.quality_feed:
        team.quality_feed = body.quality_feed
        team.routes_since = datetime.now(UTC)
    if body.incident_feed is not None and body.incident_feed != team.incident_feed:
        team.incident_feed = body.incident_feed
        team.routes_since = datetime.now(UTC)
    await _record(
        session,
        actor,
        org_id,
        "team",
        body.note,
        {
            "team": team.id,
            "name": team.name,
            "code": team.code,
            "quality": team.quality_feed,
            "incident": team.incident_feed,
        },
        before,
    )


@router.post("/{org_id}/teams/{team_id}/remove", dependencies=EDIT, status_code=204)
async def remove_group(
    org_id: UUID,
    team_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    body: ManagementNote,
) -> None:
    await _lock(session, org_id)
    team = await _group(session, org_id, team_id)
    if await session.scalar(select(Member.id).where(Member.customer_team_id == team_id)):
        raise HTTPException(409, "请先移出团队成员")
    await session.delete(team)
    await _record(
        session,
        actor,
        org_id,
        "remove_team",
        body.note,
        {"team": team.id},
        {"name": team.name, "code": team.code},
    )


def _snapshot(member: Member) -> dict[str, Any]:
    return {
        "member": member.id,
        "role": member.role,
        "name": member.display_name,
        "status": member.status,
        "team": member.customer_team_id,
        "alias": member.attribution_alias,
    }


async def _update_member(
    session: SessionDep,
    actor: ActorDep,
    member: Member,
    body: ManagedMemberEdit,
) -> None:
    before = _snapshot(member) if member.status else None
    if body.customer_team_id:
        await _group(session, member.customer_org_id, body.customer_team_id)
    if member.role != body.role:
        await protect_admin(session, member)
    member.display_name = body.display_name
    member.role = body.role
    member.attribution_alias = body.attribution_alias
    if member.customer_team_id != body.customer_team_id:
        member.joined_team_at = datetime.now(UTC)
    member.customer_team_id = body.customer_team_id
    if not before:
        session.add(member)
    await _save(session)
    await _record(
        session, actor, member.customer_org_id, "member", body.note, _snapshot(member), before
    )


@router.post("/{org_id}/members", dependencies=ADMIN, status_code=204)
async def create_managed_member(
    org_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    body: ManagedMemberCreate,
) -> None:
    await _lock(session, org_id)
    member = Member(id=uuid4(), customer_org_id=org_id, idp_subject=body.idp_subject)
    await _update_member(session, actor, member, body)


@router.put("/{org_id}/members/{member_id}", dependencies=ADMIN, status_code=204)
async def edit_managed_member(
    org_id: UUID,
    member_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    body: ManagedMemberEdit,
) -> None:
    org = await _lock(session, org_id)
    member = await get_member(session, org, member_id)
    if member.status != MemberStatus.ACTIVE:
        raise HTTPException(409, "成员已停用")
    await _update_member(session, actor, member, body)


@router.post("/{org_id}/members/{member_id}/disable", dependencies=ADMIN, status_code=204)
async def disable_managed_member(
    request: Request,
    org_id: UUID,
    member_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    body: ManagementNote,
    litellm: LiteLLMDep,
) -> None:
    org = await _lock(session, org_id)
    member = await get_member(session, org, member_id)
    await protect_admin(session, member)
    before = _snapshot(member)
    try:
        await customer.disable_member(
            session, litellm, actor, member_id, body.note, request.app.state.settings
        )
    except LiteLLMAdminError as exc:
        raise token_issue.upstream_error(exc) from exc
    member.customer_team_id = None
    await _record(session, actor, org.id, "disable", body.note, _snapshot(member), before)


async def _products(session: SessionDep, org: CustomerOrg) -> list[ProductOption]:
    market = await catalog.marketplace(session, org.price_tier, org.id)
    return [
        ProductOption(
            model=p.model, name=p.display_name or p.model, kind=p.product_kind or "single"
        )
        for p in market.models
    ]


@router.put("/{org_id}/products/{subject_id}", dependencies=ADMIN)
async def set_products(
    org_id: UUID, subject_id: UUID, session: SessionDep, actor: ActorDep, body: ProductEdit
) -> ProductScope:
    org = await _lock(session, org_id)
    target: ProductAccess = org
    kind = "org"
    if subject_id != org_id:
        team = await session.get(CustomerTeam, subject_id)
        if team is not None:
            if team.customer_org_id != org_id:
                raise HTTPException(404, "团队不属于本组织")
            target, kind = team, "team"
        else:
            member = await get_member(session, org, subject_id)
            if member.status != MemberStatus.ACTIVE:
                raise HTTPException(409, "成员已停用")
            target, kind = member, "member"
    if target.product_version != body.expected_version:
        raise HTTPException(409, "产品授权已变更，请刷新后重试")
    if body.models:
        if len(set(body.models)) != len(body.models):
            raise HTTPException(422, "产品不能重复")
        if set(body.models) - {p.model for p in await _products(session, org)}:
            raise HTTPException(422, "只能选择已向该组织上架并定价的产品")
    subject = {"subject_id": str(subject_id), "scope": kind}
    before = ProductScope.model_validate(target, from_attributes=True)
    target.product_models = sorted(body.models) if body.models is not None else None
    target.product_version += 1
    result = ProductScope.model_validate(target, from_attributes=True)
    await _record(
        session,
        actor,
        org_id,
        "products",
        body.note,
        subject | result.model_dump(),
        subject | before.model_dump(),
    )
    return result


@router.put("/{org_id}/budgets/{subject_id}", dependencies=BUDGET)
async def budget_revision(
    org_id: UUID,
    subject_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    body: BudgetEdit,
) -> BudgetRevision:
    org = await _lock(session, org_id)
    is_team = False
    if body.tag:
        target = uuid5(org_id, "billing-tag:" + body.tag)
        if subject_id not in {org_id, target}:
            raise HTTPException(422, "标签预算主体不匹配")
        subject_id = target
    elif subject_id != org_id:
        team = await session.get(CustomerTeam, subject_id)
        if team is not None:
            if team.customer_org_id != org_id:
                raise HTTPException(404, "团队不属于本组织")
            is_team = True
        else:
            member = await get_member(session, org, subject_id)
            if member.status != MemberStatus.ACTIVE:
                raise HTTPException(409, "成员已停用")
    versions = select(CustomerBudgetVersion).where(
        CustomerBudgetVersion.customer_org_id == org_id,
        CustomerBudgetVersion.subject_id == subject_id,
    )
    old = await session.scalar(
        versions.where(CustomerBudgetVersion.operation_id == body.operation_id)
    )
    params = body.model_dump(include={"tag", "cap_micros", "period", "rpm", "tpm", "webhook"})
    params["is_team"] = is_team
    if "cap_centipoints" in body.model_fields_set:
        params["cap_centipoints"] = body.cap_centipoints
    if old:
        if (
            old.version != body.expected_version + 1
            or any(getattr(old, field) != v for field, v in params.items())
            or (old.reset_at == old.effective_at) != body.reset
        ):
            raise HTTPException(409, "操作号已用于其他预算请求")
        return revision(old)
    last = await session.scalar(versions.order_by(CustomerBudgetVersion.version.desc()).limit(1))
    if (last.version if last else 0) != body.expected_version:
        raise HTTPException(409, "预算版本已变化，请刷新后重试")
    if body.reset and (not last or any(getattr(last, field) != v for field, v in params.items())):
        raise HTTPException(422, "重置仅允许沿用当前预算设置")
    # 旧版客户端调整金额时保留点数限制。只有显式提交 null 才撤销该上限。
    params.setdefault("cap_centipoints", last.cap_centipoints if last else None)
    if body.webhook and not body.cap_micros:
        raise HTTPException(422, "请先设置预算金额")
    now = datetime.now(UTC)
    now = now.replace(microsecond=now.microsecond // 1000 * 1000)
    item = CustomerBudgetVersion(
        customer_org_id=org_id,
        subject_id=subject_id,
        version=body.expected_version + 1,
        operation_id=body.operation_id,
        **params,
        effective_at=now,
        reset_at=now if body.reset else last.reset_at if last else None,
    )
    session.add(item)
    result = revision(item)
    await _record(
        session,
        actor,
        org_id,
        "reset" if body.reset else "budget",
        body.note,
        result.model_dump(),
        revision(last).model_dump() if last else None,
    )
    return result


@router.get("/{org_id}/usage", dependencies=[Depends(report)])
async def usage(
    org_id: UUID,
    session: SessionDep,
    filters: Annotated[SpendFilter, Query()],
) -> list[CustomerUsageLine]:
    await customer.load_org(session, org_id)
    return await customer_usage(session, org_id, filters)


@router.get("/{org_id}/usage.csv", response_class=Response, dependencies=[Depends(report)])
async def export_customer_usage(
    org_id: UUID,
    session: SessionDep,
    actor: ActorDep,
    filters: Annotated[SpendFilter, Query()],
) -> Response:
    await customer.load_org(session, org_id)
    rows = await customer_usage(session, org_id, filters)
    await _record(
        session,
        actor,
        org_id,
        "export",
        filters.month,
        {"filters": filters.model_dump(mode="json"), "rows": len(rows)},
    )
    return Response(
        usage_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="customer-usage.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/{org_id}/follow", dependencies=EDIT, status_code=204)
async def follow_up(org_id: UUID, body: FollowUp, session: SessionDep, actor: ActorDep) -> None:
    await _lock(session, org_id)
    await _record(
        session, actor, org_id, "follow", body.note, body.model_dump(mode="json", exclude={"note"})
    )


@router.get("/{org_id}/teams/{team_id}/observations.csv")
async def feed_export(
    org_id: UUID, team_id: UUID, session: SessionDep, actor: ActorDep
) -> Response:
    import csv
    import io

    await _group(session, org_id, team_id)
    rows = await session.execute(
        text("""SELECT (at AT TIME ZONE 'UTC')::date,stream,stage,
        count(*),count(*) filter(where not ok),round(avg(duration_ms))
        FROM team_trace_feed WHERE org_id=:org AND team_id=:team AND at>=now()-interval '30 days'
        GROUP BY 1,2,3 ORDER BY 1 DESC,2,3"""),
        {"org": org_id, "team": team_id},
    )
    buf = io.StringIO()
    out = csv.writer(buf)
    out.writerow(["日期 UTC", "站内队列", "阶段", "请求", "失败", "平均毫秒"])
    out.writerows(rows)
    await _record(session, actor, org_id, "export_feed", "团队观测汇总", {"team": team_id})
    return Response(
        buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="observations-{team_id}.csv"',
        },
    )
