"""权限复核、令牌监测和应急吊销回执。"""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import String, cast, func, select

from gw_contracts.clickhouse import ClickHouseError
from gw_contracts.litellm_admin import LiteLLMAdminError
from gw_domain.catalog import ChannelRuleError, check_token_models
from portal_api import audit, rotation, token_guard, token_issue
from portal_api.api.deps import (
    INTERNAL_CONTROL,
    ActorDep,
    LiteLLMDep,
    PrincipalDep,
    SessionDep,
    require,
    require_org,
)
from portal_api.api.schemas import AllowedCidrs, IssuedTokenOut, TokenOut
from portal_api.authz import allowed, employee_of, member_of, roles_in, roles_in_org
from portal_api.identity import GrantReview, grants
from portal_api.issue_policy import IssuePolicy, evaluate_chain
from portal_api.models import (
    AccessReview,
    ApiToken,
    CustomerOrg,
    Department,
    Employee,
    Member,
    TokenStatus,
    UsageRecord,
)

router = APIRouter()


class ReviewReport(BaseModel):
    captured_at: datetime
    snapshots: list[date]
    rows: list[GrantReview]


@router.get("/access-review")
async def access_review(
    request: Request,
    response: Response,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    month: date | None = None,
    org_id: uuid.UUID | None = None,
) -> ReviewReport:
    if org_id:
        await require_org(request, session, principal, org_id, "token", "manage")
    else:
        await require(request, session, principal, None, "audit", "read")
        await require(request, session, principal, None, "staff_account", "read")
    internal = bool(request.app.state.settings.internal_control_enabled)
    snapshots = list(
        await session.scalars(
            select(AccessReview.month)
            .where(AccessReview.internal == internal)
            .order_by(AccessReview.month.desc())
        )
    )
    if month:
        snapshot = await session.get(AccessReview, (month, internal))
        if not snapshot:
            raise HTTPException(404, "该月份没有复核快照")
        rows = [
            GrantReview.model_validate(r)
            for r in snapshot.rows
            if not org_id or (r["scope"] == "客户组织" and r["payer_id"] == str(org_id))
        ]
        at = snapshot.captured_at
    else:
        at = datetime.now(UTC)
        rows = await grants(session, internal, org_id)
    await audit.append(
        session,
        actor,
        "access.review",
        "access_review",
        str(org_id or "platform"),
        after={"month": month.isoformat() if month else None, "count": len(rows)},
    )
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return ReviewReport(captured_at=at, rows=rows, snapshots=snapshots)


class KeyDay(BaseModel):
    day: date
    calls: int = 0
    failed: int = 0
    amount_micros: int = 0
    last_at: datetime | None = None


class KeyImpact(BaseModel):
    days: list[KeyDay]
    alerts: list[str]
    source: str
    gateway: str
    can_manage: bool
    in_flight: int | None = None
    previous_id: uuid.UUID | None = None
    replacement_id: uuid.UUID | None = None


async def token_access(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    token: ApiToken,
) -> bool:
    enforcer = request.app.state.enforcer
    if token.customer_org_id:
        roles = await roles_in_org(session, principal, token.customer_org_id)
        member = await member_of(session, principal)
        own = member is not None and member.id == token.member_id
    else:
        if not request.app.state.settings.internal_control_enabled:
            raise HTTPException(404, "not found")
        roles = await roles_in(session, principal, token.department_id)
        employee = await employee_of(session, principal)
        own = employee is not None and employee.id == token.employee_id
    manage = allowed(enforcer, roles, "token", "manage")
    if manage or (
        own
        and allowed(enforcer, roles, "token", "issue_own")
        and allowed(enforcer, roles, "token", "revoke_own")
    ):
        return True
    if "auditor" in roles:
        return False
    raise HTTPException(403, "forbidden")


@router.get("/tokens/{token_id}/impact")
async def impact(
    token_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> KeyImpact:
    token = await session.get(ApiToken, token_id)
    if not token:
        raise HTTPException(404, "token not found")
    can_manage = await token_access(request, session, principal, token)
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    start = today - timedelta(days=6)
    series = {start + timedelta(days=i): KeyDay(day=start + timedelta(days=i)) for i in range(7)}
    alerts = []
    source = "客户结算"
    if token.customer_org_id:
        day = func.date(func.timezone("Asia/Shanghai", UsageRecord.occurred_at))
        for d, n, f, v, last in await session.execute(
            select(
                day,
                func.count(),
                func.count().filter(~UsageRecord.succeeded),
                func.sum(UsageRecord.bill_micros),
                func.max(UsageRecord.occurred_at),
            )
            .where(
                UsageRecord.customer_org_id == token.customer_org_id,
                UsageRecord.token_id == str(token.id),
                day.between(start, today),
            )
            .group_by(day)
        ):
            series[d] = KeyDay(day=d, calls=n, failed=f, amount_micros=v, last_at=last)
    else:
        source = "部门成本"
        ch = request.app.state.clickhouse
        try:
            if ch is None:
                raise ClickHouseError("not configured")
            rows = await ch.query(
                """
                SELECT toDate(occurred_at, 'Asia/Shanghai') AS day,
                    count() AS calls, countIf(NOT succeeded) AS failed,
                    sum(cost_micros) AS amount_micros, countIf(NOT cost_reported) AS missing,
                    toUnixTimestamp(max(occurred_at)) AS last_at
                FROM usage_event FINAL
                WHERE principal_kind='department' AND principal_id={dept:String}
                    AND token_id={token:String}
                    AND occurred_at >= toDateTime({start:Date},'Asia/Shanghai')
                    AND occurred_at < toDateTime({end:Date},'Asia/Shanghai')
                GROUP BY day
            """,
                {
                    "dept": str(token.department_id),
                    "token": str(token.id),
                    "start": start,
                    "end": today + timedelta(days=1),
                },
            )
            for row in rows:
                item = KeyDay.model_validate(row)
                series[item.day] = item
            if any(r["missing"] for r in rows):
                alerts.append("部分调用缺少成本，金额仅含已上报部分")
        except (httpx.HTTPError, ClickHouseError):
            series = {}
            alerts.append("用量服务暂不可用，可继续吊销")
    days = list(series.values())
    if days and days[-1].calls >= max(10, sum(d.calls for d in days[:-1]) / 2):
        alerts.append("今日调用已达到前六日均值的三倍，且不少于十次")
    if sum(d.failed for d in days):
        alerts.append("近七天有调用失败，请核对调用日志")
    if token.expires_at and token.status == TokenStatus.ACTIVE:
        remaining = token.expires_at - datetime.now(UTC)
        if remaining <= timedelta(days=7):
            alerts.append("已过期" if remaining <= timedelta() else "将在七天内过期")
    try:
        projected = await admin.find_key_hash(str(token.id))
        if projected:
            gateway = (
                "已投影"
                if token.litellm_key_hash == projected and token.status == TokenStatus.ACTIVE
                else "投影不一致"
            )
        else:
            gateway = (
                "网关管理端已无此令牌" if token.status == TokenStatus.REVOKED else "未找到投影"
            )
    except LiteLLMAdminError:
        gateway = "网关回执待核对"
    live = await token_guard.activity(request.app.state.settings, token_id)
    await audit.append(
        session,
        actor,
        "token.impact",
        "api_token",
        str(token_id),
        after={
            "gateway": gateway,
            "in_flight": live,
            "calls": sum(d.calls for d in days) if days else None,
            "amount_micros": sum(d.amount_micros for d in days) if days else None,
        },
    )
    await session.commit()
    replacement = await session.scalar(
        select(ApiToken.id).where(
            ApiToken.previous_id == token_id,
            ApiToken.status.in_([TokenStatus.ACTIVE, TokenStatus.PENDING]),
        )
    )
    return KeyImpact(
        in_flight=live,
        previous_id=token.previous_id,
        replacement_id=replacement,
        days=days,
        alerts=alerts,
        source=source,
        gateway=gateway,
        can_manage=can_manage,
    )


class PolicyTrial(BaseModel):
    policy: IssuePolicy
    models: list[str] = Field(default_factory=list, max_length=50)
    sources: AllowedCidrs = Field(default_factory=list)


class PolicyChange(BaseModel):
    policy: IssuePolicy
    previous: IssuePolicy
    reason: str = Field(max_length=500, pattern=r"\S")


async def policy_department(
    uid: uuid.UUID,
    session: SessionDep,
    request: Request,
    principal: PrincipalDep,
    *,
    lock: bool = False,
) -> Department:
    await require(request, session, principal, None, "staff_role", "manage")
    dept = await session.get(Department, uid, with_for_update=lock)
    if not dept:
        raise HTTPException(404, "部门不存在")
    return dept


@router.get("/departments/{uid}/issue-policy", dependencies=INTERNAL_CONTROL)
async def current_policy(
    uid: uuid.UUID, session: SessionDep, request: Request, principal: PrincipalDep
) -> IssuePolicy:
    dept = await policy_department(uid, session, request, principal)
    return IssuePolicy.model_validate(dept.issue_policy)


@router.post("/departments/{uid}/issue-policy/simulate", dependencies=INTERNAL_CONTROL)
async def simulate_policy(
    uid: uuid.UUID,
    body: PolicyTrial,
    session: SessionDep,
    request: Request,
    principal: PrincipalDep,
    actor: ActorDep,
) -> list[str]:
    await policy_department(uid, session, request, principal)
    return await evaluate_chain(session, uid, actor, body.models, body.sources, body.policy)


@router.put("/departments/{uid}/issue-policy", dependencies=INTERNAL_CONTROL)
async def update_policy(
    uid: uuid.UUID,
    body: PolicyChange,
    session: SessionDep,
    request: Request,
    principal: PrincipalDep,
    actor: ActorDep,
) -> IssuePolicy:
    dept = await policy_department(uid, session, request, principal, lock=True)
    if body.previous != IssuePolicy.model_validate(dept.issue_policy):
        raise HTTPException(409, "策略已被修改，请重新加载")
    before = dept.issue_policy
    dept.issue_policy = body.policy.model_dump(exclude_defaults=True)
    await audit.append(
        session,
        actor,
        "department.issue_policy",
        "department",
        str(uid),
        before=before,
        after=dept.issue_policy,
        note=body.reason,
    )
    await session.commit()
    return body.policy


class MemberMetrics(BaseModel):
    calls: int
    billed_micros: int
    active: int
    limited: int


@router.get("/customer-orgs/{org_id}/member-metrics")
async def member_metrics(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> dict[str, MemberMetrics]:
    await require_org(request, session, principal, org_id, "member", "manage")
    await require_org(request, session, principal, org_id, "ledger", "read")
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    usage = (
        select(
            UsageRecord.token_id,
            func.count().label("calls"),
            func.sum(UsageRecord.bill_micros).label("billed"),
        )
        .where(
            UsageRecord.customer_org_id == org_id,
            UsageRecord.occurred_at
            >= now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
            UsageRecord.occurred_at <= now,
        )
        .group_by(UsageRecord.token_id)
        .subquery()
    )
    active = (ApiToken.status == TokenStatus.ACTIVE) & (
        ApiToken.expires_at.is_(None) | (ApiToken.expires_at > now)
    )
    limited = (
        ApiToken.limit_daily_micros.is_not(None)
        | ApiToken.limit_monthly_micros.is_not(None)
        | ApiToken.limit_total_micros.is_not(None)
    )
    metrics = await session.execute(
        select(
            ApiToken.member_id,
            func.sum(usage.c.calls),
            func.sum(usage.c.billed),
            func.count().filter(active),
            func.count().filter(active & limited),
        )
        .outerjoin(usage, usage.c.token_id == cast(ApiToken.id, String))
        .where(ApiToken.customer_org_id == org_id)
        .group_by(ApiToken.member_id)
    )
    result = {
        str(m): MemberMetrics(calls=n or 0, billed_micros=bill or 0, active=a, limited=lim)
        for m, n, bill, a, lim in metrics
    }
    await audit.append(session, actor, "member.metrics", "customer_org", str(org_id))
    await session.commit()
    return result


class RotateKey(BaseModel):
    hours: int = Field(ge=0, le=168)
    minutes: int = Field(default=0, ge=0, le=59, strict=True)
    emergency_suffix: str | None = Field(default=None, pattern=r"^[a-f0-9]{4}$")
    alias: str = Field(min_length=1, max_length=100, pattern=r"\S")


@router.post("/tokens/{token_id}/rotate", status_code=201)
async def rotate_token(
    token_id: uuid.UUID,
    body: RotateKey,
    request: Request,
    response: Response,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> IssuedTokenOut:
    old = await session.get(ApiToken, token_id)
    if not old:
        raise HTTPException(404, "token not found")
    if not await token_access(request, session, principal, old):
        raise HTTPException(403, "forbidden")
    shared = {"read": True}
    experiments = False
    if old.customer_org_id:
        org = await session.get(CustomerOrg, old.customer_org_id, with_for_update=shared)
        member = await session.get(
            Member, old.member_id, with_for_update=shared, populate_existing=True
        )
        if (
            not org
            or org.status.value != "active"
            or not member
            or member.status.value != "active"
            or member.customer_org_id != org.id
        ):
            raise HTTPException(409, "客户组织或成员不可用")
    elif old.employee_id:
        dept = await session.get(
            Department, old.department_id, with_for_update=shared, populate_existing=True
        )
        if dept is None or dept.status.value != "active":
            raise HTTPException(409, "部门不可用")
        experiments = dept.experiment_access
        employee = await session.get(
            Employee, old.employee_id, with_for_update=shared, populate_existing=True
        )
        if (
            not employee
            or employee.status.value != "active"
            or employee.department_id != old.department_id
        ):
            raise HTTPException(409, "员工已停用或调岗")
    else:
        raise HTTPException(409, "项目服务账号请通过项目管理单独换发")
    old = await token_issue.lock_token(session, token_id)
    try:
        check_token_models(
            old.models, customer=bool(old.customer_org_id), experiment_access=experiments
        )
    except ChannelRuleError as exc:
        raise HTTPException(409, "原令牌的模型授权已失效") from exc
    if body.alias == old.alias or await session.scalar(
        select(ApiToken.id).where(
            ApiToken.previous_id == old.id,
            ApiToken.status.in_([TokenStatus.PENDING, TokenStatus.ACTIVE]),
        )
    ):
        raise HTTPException(409, "请换用新名称，并确认尚未发起轮换")
    if old.previous_id:
        prev = await session.get(ApiToken, old.previous_id)
        if (
            prev
            and prev.status == TokenStatus.ACTIVE
            and (not prev.expires_at or prev.expires_at > datetime.now(UTC))
        ):
            raise HTTPException(409, "请先完成上一次迁移")
    fuse = (
        request.app.state.settings.customer_key_daily_fuse_micros if old.customer_org_id else None
    )
    if body.hours and body.minutes:
        raise HTTPException(422, "请只选择一种宽限单位")
    if not (body.hours or body.minutes) and body.emergency_suffix != str(token_id)[-4:]:
        raise HTTPException(422, "请核对待吊销令牌编号后四位")
    plan = await rotation.prepare(admin, old, body.hours, fuse, body.minutes)
    candidate = ApiToken(
        id=uuid.uuid4(),
        alias=body.alias,
        department_id=old.department_id,
        project_id=old.project_id,
        application_id=old.application_id,
        employee_id=old.employee_id,
        customer_org_id=old.customer_org_id,
        member_id=old.member_id,
        allowed_cidrs=list(old.allowed_cidrs),
        models=list(old.models),
        portal_policy=dict(old.portal_policy),
        expires_at=old.expires_at,
        previous_id=old.id,
    )
    issued = await token_issue.issue(
        session,
        admin,
        actor,
        candidate,
        daily_fuse_micros=fuse,
        plan=plan,
        settings=request.app.state.settings,
    )
    response.headers["Cache-Control"] = "no-store"
    return IssuedTokenOut(
        **TokenOut.model_validate(issued.token).model_dump(), key=issued.plaintext
    )
