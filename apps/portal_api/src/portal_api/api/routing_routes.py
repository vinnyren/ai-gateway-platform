"""全局路由策略。以审计链上的不可变修订为准，写入和回读失败都允许重试。"""

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import String, cast, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import valkey
from gw_contracts.inference import normalize_chat, normalize_google
from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from gw_contracts.routing import (
    ADVANCED_CACHE,
    CACHE_PREFIX,
    CACHE_STATE,
    ROUTER_REVISION,
    RUNTIME_FIELDS,
    cache_profiles,
    fingerprint,
)
from gw_domain.catalog import Provider
from gw_domain.moderation import estimate_tokens
from portal_api import audit, internal_models, limits_board
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.key_rules import REVISION
from portal_api.models import AuditLog, CustomerOrg, CustomerOrgStatus, Project
from portal_api.routing_policy import RouteDeployment, RoutingPolicy
from portal_api.routing_policy import deployments as _deployments
from portal_api.routing_simulation import (
    RoutingChange,
    RoutingDecision,
    RoutingSimulation,
    RoutingSubmission,
    simulate,
)


async def _read(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "integration", "read")


router = APIRouter(prefix="/api/v1/routing", dependencies=[Depends(_read)])
HISTORY = select(AuditLog).where(AuditLog.action == REVISION).order_by(AuditLog.id.desc())
LOCK = text("SELECT pg_advisory_xact_lock(hashtext('portal.routing'))")
SIMULATE = "routing.simulate"
SUBMIT = "routing.submit"
DECISIONS = ("routing.approve", "routing.reject", "routing.withdraw")


def _simulation(row: AuditLog) -> RoutingSimulation:
    return RoutingSimulation.model_validate(
        {
            **(row.after or {}),
            "simulation_id": row.id,
            "actor": row.actor,
            "note": row.note,
            "at": row.occurred_at,
        }
    )


async def _pending(session: AsyncSession, revision: int) -> list[RoutingSimulation]:
    # 新版本自动淘汰旧基线的所有仿真。先排除已裁决单据，再取最近 20 单。
    decided = select(AuditLog.resource_id).where(
        AuditLog.id > revision, AuditLog.action.in_(DECISIONS)
    )
    submitted = select(AuditLog.resource_id).where(
        AuditLog.id > revision,
        AuditLog.action == SUBMIT,
        AuditLog.resource_id.not_in(decided),
    )
    rows = await session.scalars(
        select(AuditLog)
        .where(
            AuditLog.action == SIMULATE,
            AuditLog.id > revision,
            cast(AuditLog.id, String).in_(submitted),
        )
        .order_by(AuditLog.id.desc())
        .limit(20)
    )
    return [_simulation(row) for row in rows]


class RoutingVersion(BaseModel):
    revision: int
    actor: str
    applicant: str | None
    approval_note: str | None
    simulation_id: int | None
    note: str
    at: datetime
    policy: RoutingPolicy


class RouteSpend(BaseModel):
    provider: Provider
    daily: float
    spend: float
    reset_at: str | None


class CircuitStatus(BaseModel):
    state: Literal["open", "manual", "half_open", "probing", "closed"]
    samples: int = Field(ge=0)
    failures: int = Field(ge=0)
    seconds: int = Field(ge=0)
    opened: datetime | None
    probed: datetime | None
    recovered: datetime | None


class TrafficSummary(BaseModel):
    path: str = Field(pattern=r"^/[a-z0-9/]+$", max_length=64)
    requests: int
    streamed: int
    cache_hits: int = 0
    media_quantity: int = 0
    interrupted: int
    failed: int
    fallbacks: int
    retries: int
    first_samples: int
    overhead_p99_ms: float | None
    mean_ms: float
    latest_error: str = Field(pattern=r"^[a-z0-9_]{0,64}$")


class HarnessSummary(BaseModel):
    kind: Literal["agent", "mcp", "a2a"]
    requests: int = Field(ge=0)
    failures: int = Field(ge=0)
    tokens: int = Field(ge=0)


class SemanticMetrics(BaseModel):
    queries: int = Field(ge=0)
    hits: int = Field(ge=0)
    waited: int = Field(ge=0)
    timed_out: int = Field(ge=0)


class InternalTarget(BaseModel):
    alias: str
    enabled: bool


class InternalRouteChange(InternalTarget, extra="forbid"):
    revision: int = Field(ge=1)
    target: str = Field(min_length=1, max_length=128)


class RoutingBoard(BaseModel):
    internal_routes: dict[str, InternalTarget] | None = None
    semantic_metrics: SemanticMetrics | None
    harness: list[HarnessSummary] | None
    affinity_shared: bool | None
    affinity_ttl: int | None
    waiting: int | None
    circuits: dict[str, CircuitStatus] | None
    traffic: list[TrafficSummary] | None
    revision: int
    observed: str
    policy: RoutingPolicy
    history: list[RoutingVersion]
    pending: list[RoutingSimulation]
    production: bool
    billing_circuit_open: bool | None
    queued: int | None
    rejected: int | None
    semantic_customers: dict[str, str] = Field(default_factory=dict)
    semantic_opt_ins: int | None
    deployments: list[RouteDeployment]
    state: Literal["new", "matched", "drift", "unavailable"]
    differences: list[str]
    issues: list[str]
    preflight: bool | None
    redis_ready: bool
    in_flight: int | None
    active_limit: int | None
    dynamic_loaded: bool
    approved_caches: list[str]
    cache_backend: str | None
    cache_ttl: float | None
    cache_isolated: bool
    cache_enabled: bool
    spend: list[RouteSpend]
    checked_at: datetime


async def _history(session: AsyncSession) -> list[RoutingVersion]:
    rows = await session.scalars(HISTORY.limit(20))
    return [
        RoutingVersion(
            revision=r.id,
            actor=r.actor,
            applicant=_mapping(r.before).get("applicant"),
            approval_note=_mapping(r.before).get("approval_note"),
            simulation_id=_mapping(r.before).get("simulation_id"),
            note=r.note or "",
            at=r.occurred_at,
            policy=RoutingPolicy.model_validate(r.after),
        )
        for r in rows
    ]


async def _fetch(admin: LiteLLMAdmin, path: str) -> dict[str, Any] | None:
    try:
        data = await admin._call("GET", path)
        return data if isinstance(data, dict) else None
    except (LiteLLMAdminError, ValueError):
        return None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


class Projection:
    def __init__(
        self,
        router_info: dict[str, Any] | None,
        cache_info: dict[str, Any] | None,
        runtime: dict[str, Any] | None,
    ):
        self.issues: list[str] = []
        self.router = _mapping((router_info or {}).get("current_values"))
        self.source = _mapping((router_info or {}).get("source"))
        self.profiles = cache_profiles((runtime or {}).get("cache_profiles"))
        self.cache = _mapping((cache_info or {}).get("current_values"))
        self.runtime = runtime or {}
        self.budgets: dict[str, Any] | None = None
        if not self.router or not self.source:
            self.issues.append("无法读取网关路由配置")
        if not isinstance((cache_info or {}).get("current_values"), dict):
            self.issues.append("无法读取响应缓存配置")
        if not _mapping(self.runtime.get("fields")):
            self.issues.append("未取得进程回读，请核对网关扩展版本和管理凭据")
        elif self.runtime.get("preflight") is not True:
            self.issues.append("调用前检查未开启，请核对部署配置")

    def observed(self, deployments: list[RouteDeployment]) -> str:
        return fingerprint(
            [
                {k: self.router.get(k) for k in RoutingPolicy().native()},
                {k: self.source.get(k) for k in RoutingPolicy().native()},
                self.cache,
                self.profiles,
                {
                    provider: [_mapping(row).get("budget_limit"), _mapping(row).get("time_period")]
                    for provider, row in _mapping((self.budgets or {}).get("providers")).items()
                },
                # 计数和最近探测时间不断变化，不参与版本比较。
                {
                    k: self.runtime.get(k)
                    for k in (
                        "global_limit",
                        "limit_source",
                        "dynamic_settings",
                        "dynamic_source",
                        "dynamic_loaded",
                        "fields",
                        "preflight",
                        "session_affinity",
                        "enforce_limits",
                        "budget_active",
                        "cache",
                        "cache_enabled",
                        "semantic_consent_revision",
                        "semantic_opt_ins",
                        "redis_ready",
                    )
                },
                [d.model_dump(mode="json", exclude={"health", "health_at"}) for d in deployments],
            ]
        )

    @property
    def managed_cache(self) -> bool:
        return str(self.cache.get("namespace", "")).startswith(CACHE_PREFIX)

    def check(
        self, expected: str, policy: RoutingPolicy, deployments: list[RouteDeployment]
    ) -> None:
        if self.issues:
            raise HTTPException(503, "、".join(self.issues))
        if expected != self.observed(deployments):
            raise HTTPException(409, "网关配置或渠道已变化，请刷新并重新仿真")
        if any(self.source.get(k) in ("env", "config") for k in policy.native()):
            raise HTTPException(409, "部分字段由部署文件管理，请先核对配置归属")
        if (
            self.runtime.get("limit_source") in ("env", "config")
            and (self.runtime.get("global_limit") or 0) != policy.global_limit
        ):
            raise HTTPException(409, "全局并发上限由部署配置管理")
        if policy.dynamic and self.runtime.get("dynamic_source") in ("env", "config"):
            raise HTTPException(409, "动态限流规则由部署配置管理")
        checks = self.router.get("optional_pre_call_checks") or []
        if not isinstance(checks, list) or any(
            c not in ("session_affinity", "enforce_model_rate_limits") for c in checks
        ):
            raise HTTPException(409, "已有其他调用前检查，请先核对网关配置")
        if (
            policy.cache != "off"
            and not self.managed_cache
            and (self.runtime.get("cache_enabled") or self.cache.get("namespace"))
        ):
            raise HTTPException(409, "已接入外部响应缓存，请先迁移至隔离配置")
        if policy.cache in ADVANCED_CACHE and policy.cache not in self.profiles:
            raise HTTPException(409, "当前网关未批准该缓存后端")
        if (
            policy.cache.endswith("-semantic")
            and not policy.admission.semantic_customers
            and not _count(
                self.runtime.get("semantic_deployed_opt_ins", self.runtime.get("semantic_opt_ins"))
            )
        ):
            raise HTTPException(409, "网关尚未登记租户的语义缓存授权")
        if policy.cache == "redis" and self.runtime.get("redis_ready") is not True:
            raise HTTPException(409, "网关未预置响应缓存连接")

    def differences(self, policy: RoutingPolicy, revision: int) -> list[str]:
        native = policy.native()
        diff = [
            k
            for k, v in native.items()
            if k not in self.router or fingerprint(self.router[k]) != fingerprint(v)
        ]
        fields = _mapping(self.runtime.get("fields"))
        diff.extend(
            "runtime." + k for k in RUNTIME_FIELDS if fields.get(k) != fingerprint(native[k])
        )
        if self.runtime.get("session_affinity") is not policy.sticky:
            diff.append("runtime.session_affinity")
        if self.runtime.get("enforce_limits") is not policy.enforce_limits:
            diff.append("runtime.enforce_model_rate_limits")
        if self.runtime.get("budget_active") is not bool(policy.budgets):
            diff.append("runtime.provider_budget_config")
        if policy.cache != "off" or self.managed_cache:
            if policy.cache in ADVANCED_CACHE and policy.cache not in self.profiles:
                return [*diff, "runtime.cache"]
            cache = policy.cache_settings(revision, self.profiles)
            if any(self.cache.get(k) != v for k, v in cache.items()):
                diff.append("cache_settings")
            if self.runtime.get("cache") != fingerprint({k: cache[k] for k in CACHE_STATE}):
                diff.append("runtime.cache")
        if (self.runtime.get("global_limit") or 0) != policy.global_limit:
            diff.append("runtime.global_limit")
        if policy.dynamic and self.runtime.get("dynamic_loaded") is not True:
            diff.append("runtime.dynamic_loaded")
        if (policy.dynamic or self.runtime.get("dynamic_source") == "db") and self.runtime.get(
            "dynamic_settings"
        ) != fingerprint(policy.dynamic_settings()):
            diff.append("runtime.dynamic_settings")
        if (
            policy.cache.endswith("-semantic")
            and not policy.admission.semantic_customers
            and not _count(
                self.runtime.get("semantic_deployed_opt_ins", self.runtime.get("semantic_opt_ins"))
            )
        ):
            diff.append("runtime.semantic_opt_ins")
        if self.runtime.get("cache_enabled") is not (policy.cache != "off"):
            diff.append("runtime.cache_enabled")
        return diff


async def _readback(admin: LiteLLMAdmin) -> Projection:
    return Projection(
        *await asyncio.gather(
            _fetch(admin, "/router/settings"),
            _fetch(admin, "/cache/settings"),
            _fetch(admin, "/gw/routing/runtime"),
        )
    )


async def _snapshot(
    session: AsyncSession, admin: LiteLLMAdmin
) -> tuple[Projection, list[RouteDeployment]]:
    observed = await _readback(admin)
    if observed.runtime.get("budget_active"):
        observed.budgets = await _fetch(admin, "/provider/budgets")
        if observed.budgets is None:
            observed.issues.append("供应商预算尚未加载，请等待同步后核对")
    deployments = await _deployments(session)
    cooldowns = observed.runtime.get("cooldowns")
    if isinstance(cooldowns, list):
        for d in deployments:
            d.cooldown = d.name in cooldowns
    return observed, deployments


async def _board(
    session: AsyncSession, admin: LiteLLMAdmin, production: bool, error: str | None = None
) -> RoutingBoard:
    history = await _history(session)
    latest = history[0] if history else None
    policy = latest.policy if latest else RoutingPolicy()
    observed, deployments = await _snapshot(session, admin)
    issues = observed.issues
    if observed.runtime.get("global_limit") and observed.runtime.get("in_flight") is None:
        issues.append("无法读取全局并发计数，请检查网关 Valkey")
    if error:
        issues.append(error)
    diff = observed.differences(policy, latest.revision) if latest else []
    health, backlog = await asyncio.gather(
        _fetch(admin, "/health/latest"), _fetch(admin, "/health/backlog")
    )
    checks = _mapping((health or {}).get("latest_health_checks"))
    for deployment in deployments:
        check = _mapping(checks.get(deployment.name))
        if check.get("model_id") != deployment.name:
            continue
        if check.get("status") in ("healthy", "unhealthy", "partial"):
            deployment.health = check["status"]
            with contextlib.suppress(KeyError, ValueError, TypeError):
                deployment.health_at = datetime.fromisoformat(check["checked_at"])
    try:
        policy.check(deployments, production=production)
    except ValueError as exc:
        issues.append(str(exc))
    spend: list[RouteSpend] = []
    if policy.budgets or observed.runtime.get("budget_active"):
        providers = _mapping((observed.budgets or {}).get("providers"))
        if set(providers) != {b.provider.value for b in policy.budgets}:
            diff.append("runtime.providers")
        for budget in policy.budgets:
            row = _mapping(providers.get(budget.provider.value))
            if row.get("time_period") != "1d" or row.get("budget_limit") != budget.daily:
                diff.append("runtime." + budget.provider.value)
            elif isinstance(row.get("spend"), float | int):
                reset = row.get("budget_reset_at")
                spend.append(
                    RouteSpend(
                        provider=budget.provider,
                        daily=budget.daily,
                        spend=row["spend"],
                        reset_at=str(reset) if reset is not None else None,
                    )
                )
            else:
                issues.append("供应商用量回读异常")
    states = observed.runtime.get("circuits")
    traffic = observed.runtime.get("traffic")
    circuits = None
    samples = None
    if isinstance(states, dict):
        with contextlib.suppress(ValidationError):
            circuits = {
                d.name: CircuitStatus.model_validate(states[d.name])
                for d in deployments
                if d.name in states
            }
    if isinstance(traffic, list):
        with contextlib.suppress(ValidationError):
            samples = [TrafficSummary.model_validate(item) for item in traffic]
    harness = None
    if isinstance(rows := observed.runtime.get("harness"), list):
        with contextlib.suppress(ValidationError):
            harness = [HarnessSummary.model_validate(item) for item in rows]
    semantic = None
    if isinstance(metrics := observed.runtime.get("semantic_metrics"), dict):
        with contextlib.suppress(ValidationError):
            semantic = SemanticMetrics.model_validate(metrics)
    return RoutingBoard(
        semantic_metrics=semantic,
        harness=harness,
        affinity_shared=observed.runtime.get("affinity_shared"),
        affinity_ttl=_count(observed.runtime.get("affinity_ttl")),
        waiting=_count(observed.runtime.get("waiting")),
        circuits=circuits,
        traffic=samples,
        revision=latest.revision if latest else 0,
        observed=observed.observed(deployments),
        production=production,
        pending=await _pending(session, latest.revision if latest else 0),
        queued=_count((backlog or {}).get("queued_requests")),
        rejected=_count((backlog or {}).get("rejected_requests")),
        billing_circuit_open=observed.runtime.get("billing_circuit_open"),
        semantic_opt_ins=_count(observed.runtime.get("semantic_opt_ins")),
        policy=policy,
        history=history,
        deployments=deployments,
        state="unavailable" if issues else "drift" if diff else "matched" if latest else "new",
        differences=diff,
        issues=issues,
        spend=spend,
        checked_at=datetime.now(UTC),
        preflight=observed.runtime.get("preflight"),
        redis_ready=observed.runtime.get("redis_ready") is True,
        active_limit=observed.runtime.get("global_limit"),
        in_flight=observed.runtime.get("in_flight"),
        dynamic_loaded=observed.runtime.get("dynamic_loaded") is True,
        approved_caches=sorted(observed.profiles),
        cache_backend=observed.runtime.get("cache_type"),
        cache_ttl=observed.runtime.get("cache_ttl"),
        cache_isolated=observed.runtime.get("cache_isolated") is True,
        cache_enabled=observed.runtime.get("cache_enabled") is True,
    )


@router.get("/governance")
async def capacity_snapshot(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> limits_board.LimitsSnapshot:
    await require(request, session, principal, None, "integration", "manage")
    history = await _history(session)
    settings = request.app.state.settings
    return await limits_board.snapshot(
        session,
        settings.gateway_valkey_url or settings.valkey_url,
        (history[0].policy if history else RoutingPolicy()).admission,
    )


@router.get("")
async def routing_state(
    request: Request, session: SessionDep, litellm: LiteLLMDep, principal: PrincipalDep
) -> RoutingBoard:
    board = await _board(session, litellm, request.app.state.settings.env == "prod")
    scope = await internal_models.scope_for(request, session)
    if scope and await internal_models.visible(request, session, principal):
        _, bindings = await scope.routes(session)
        board.internal_routes = {k: InternalTarget.model_validate(v) for k, v in bindings.items()}
    try:
        await require(request, session, principal, None, "customer_org", "read")
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
    else:
        active = (
            select(CustomerOrg.id, CustomerOrg.name)
            .where(CustomerOrg.status == CustomerOrgStatus.ACTIVE)
            .order_by(CustomerOrg.name)
        )
        board.semantic_customers = {str(k): v for k, v in await session.execute(active)}
    return board


@router.put("/internal")
async def update_internal_route(
    cmd: InternalRouteChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> InternalTarget:
    scope = await internal_models.scope_for(request, session)
    if not scope:
        raise HTTPException(404, "未启用内部路由")
    await internal_models.authorize_write(request, session, principal)
    await require(request, session, principal, None, "integration", "manage")
    config = await scope.guard(session, request)
    if cmd.revision != config["revision"]:
        raise HTTPException(409, "路由已改变，请刷新后重新核对")
    if cmd.target not in scope.models or cmd.alias not in config["models"]:
        raise HTTPException(422, "请选择已登记的路由入口和目标模型")
    scope.check_owner(cmd.target[4:], principal.subject)
    scope.check_owner(cmd.alias, principal.subject)
    routes = config["routes"]
    routes[cmd.target] = dict(alias=cmd.alias, enabled=cmd.enabled)
    await scope.publish(session, actor, routes, cmd.target)
    await session.commit()
    return InternalTarget.model_validate(routes[cmd.target])


async def _validate(
    body: RoutingChange | RoutingSimulation,
    production: bool,
    session: AsyncSession,
    litellm: LiteLLMAdmin,
) -> tuple[RoutingPolicy, RoutingPolicy, Projection, list[RouteDeployment]]:
    history = await _history(session)
    if (history[0].revision if history else 0) != body.previous:
        raise HTTPException(409, "版本已变更，请刷新并重新仿真")
    policy = body.policy
    if body.restore is not None:
        policy = next((v.policy for v in history if v.revision == body.restore), None)
        if policy is None:
            raise HTTPException(404, "版本不存在或已超出可恢复范围")
        if body.policy is not None and policy != body.policy:
            raise HTTPException(409, "恢复目标与仿真不符")
    assert policy is not None
    remote, deployments = await _snapshot(session, litellm)
    try:
        policy.check(deployments, production=production)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    tenants = policy.admission.semantic_customers
    if tenants and set(tenants) != set(
        await session.scalars(
            select(CustomerOrg.id).where(
                CustomerOrg.id.in_(tenants), CustomerOrg.status == CustomerOrgStatus.ACTIVE
            )
        )
    ):
        raise HTTPException(422, "仅允许已开户且不重复的语义缓存授权主体")
    projects = {p.project for p in policy.admission.projects}
    if projects and projects != set(
        await session.scalars(select(Project.id).where(Project.id.in_(projects)))
    ):
        raise HTTPException(422, "项目预算引用了不存在的项目")
    if policy.admission.ceilings:
        subjects = {(s.level, s.id) for s in await limits_board.targets(session)}
        if any(
            c.level != "organization" and (c.level, c.subject) not in subjects
            for c in policy.admission.ceilings
        ):
            raise HTTPException(422, "预算主体不存在或令牌已停用，请移除失效行")
    remote.check(body.observed, policy, deployments)
    return history[0].policy if history else RoutingPolicy(), policy, remote, deployments


@router.post("/simulate")
async def simulate_routing(
    body: RoutingChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> RoutingSimulation:
    await require(request, session, principal, None, "integration", "manage")
    before, policy, remote, deployments = await _validate(
        body, request.app.state.settings.env == "prod", session, litellm
    )
    report = await simulate(
        session,
        body,
        before,
        policy,
        deployments,
        remote.differences(before, body.previous) if body.previous else [],
    )
    row = await audit.append(
        session,
        actor,
        SIMULATE,
        "routing",
        "global",
        after=report.model_dump(mode="json"),
        note=body.note,
    )
    await session.commit()
    return _simulation(row)


async def _proposal(
    session: AsyncSession, simulation_id: int, *, submitted: bool
) -> RoutingSimulation:
    await session.execute(LOCK)
    row = await session.get(AuditLog, simulation_id)
    if row is None or row.action != SIMULATE or row.realm != STAFF_REALM:
        raise HTTPException(404, "未找到仿真报告")
    status = await session.scalar(
        select(AuditLog.action)
        .where(
            AuditLog.resource_id == str(simulation_id),
            AuditLog.action.in_((SUBMIT, *DECISIONS)),
        )
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    if status != (SUBMIT if submitted else None):
        raise HTTPException(409, "仿真报告未提交或已处理，请刷新核对")
    return _simulation(row)


@router.post("/submit")
async def submit_routing(
    body: RoutingSubmission,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> RoutingBoard:
    await require(request, session, principal, None, "integration", "manage")
    proposal = await _proposal(session, body.simulation_id, submitted=False)
    if proposal.actor != actor.subject:
        raise HTTPException(403, "仅仿真发起人可提交审批")
    production = request.app.state.settings.env == "prod"
    await _validate(proposal, production, session, litellm)
    await audit.append(session, actor, SUBMIT, "routing", str(body.simulation_id))
    await session.commit()
    return await _board(session, litellm, production)


@router.post("/reject")
async def reject_routing(
    body: RoutingDecision,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> RoutingBoard:
    await require(request, session, principal, None, "integration", "manage")
    proposal = await _proposal(session, body.simulation_id, submitted=True)
    action = "routing.withdraw" if proposal.actor == actor.subject else "routing.reject"
    await audit.append(session, actor, action, "routing", str(body.simulation_id), note=body.note)
    await session.commit()
    return await _board(session, litellm, request.app.state.settings.env == "prod")


@router.put("")
async def publish_routing(
    body: RoutingDecision,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> RoutingBoard:
    await require(request, session, principal, None, "integration", "manage")
    proposal = await _proposal(session, body.simulation_id, submitted=True)
    if proposal.actor == actor.subject:
        raise HTTPException(403, "变更须由另一名网关管理员审批")
    production = request.app.state.settings.env == "prod"
    _, policy, remote, _ = await _validate(proposal, production, session, litellm)
    if policy.cache == "redis":
        try:
            result = await litellm._call(
                "POST", "/cache/settings/test", json={"cache_settings": {"type": "redis"}}
            )
        except (LiteLLMAdminError, ValueError):
            result = None
        if _mapping(result).get("status") != "success":
            raise HTTPException(503, "响应缓存连接测试失败")
    await audit.append(
        session, actor, "routing.approve", "routing", str(body.simulation_id), note=body.note
    )
    event = await audit.append(
        session,
        actor,
        REVISION,
        "routing",
        "global",
        before={
            "previous": proposal.previous,
            "restore": proposal.restore,
            "simulation_id": proposal.simulation_id,
            "applicant": proposal.actor,
            "approval_note": body.note,
        },
        after=policy.model_dump(mode="json"),
        note=proposal.note,
    )
    # 先提交期望值。第二次取锁后若已被新版本取代，禁止把旧配置覆盖到网关。
    await session.commit()
    await session.execute(LOCK)
    if (await _history(session))[0].revision != event.id:
        raise HTTPException(409, "发布已被新版本取代")
    error = None
    try:
        # 上一次校验与实际下发之间可能发生渠道变更或外部写入。此时保留修订，
        # 停止投影，等待管理员按新基线重新仿真。
        remote, deployments = await _snapshot(session, litellm)
        remote.check(proposal.observed, policy, deployments)
        payload: dict[str, Any] = {"router_settings": policy.native()}
        if (remote.runtime.get("global_limit") or 0) != policy.global_limit:
            if policy.global_limit:
                payload["general_settings"] = {"global_max_parallel_requests": policy.global_limit}
            else:
                await litellm._call(
                    "POST",
                    "/config/field/delete",
                    json={
                        "config_type": "general_settings",
                        "field_name": "global_max_parallel_requests",
                    },
                )
        if policy.dynamic or remote.runtime.get("dynamic_source") == "db":
            payload["litellm_settings"] = {
                "priority_reservation_settings": policy.dynamic_settings()
            }
        await litellm._call("POST", "/config/update", json=payload)
        settings = request.app.state.settings
        if settings.litellm_master_key.get_secret_value():
            try:
                async with (
                    asyncio.timeout(1),
                    valkey.connect(settings.gateway_valkey_url or settings.valkey_url) as cache,
                ):
                    # 只广播失效信号。策略来自网关自己的数据库，禁止从缓存注入。
                    await cache.set(ROUTER_REVISION, str(event.id), ex=300)
            except Exception:
                error = "配置已写入，副本刷新通知未确认。请检查共享缓存并逐节点核对"
        if policy.cache != "off" or remote.managed_cache:
            await litellm._call(
                "POST",
                "/cache/settings",
                json={"cache_settings": policy.cache_settings(event.id, remote.profiles)},
            )
    except HTTPException as exc:
        error = f"修订已保存，未下发。{exc.detail}"
    except (LiteLLMAdminError, ValueError):
        error = "修订已保存，但网关写入未确认。请重新核对，必要时重新同步"
    # 预算和动态限流设置由扩展按秒读取本进程的已加载配置。
    if error is None and (
        policy.budgets
        or remote.runtime.get("budget_active")
        or (remote.runtime.get("session_affinity") and not policy.sticky)
        or policy.dynamic
        or remote.runtime.get("dynamic_source") == "db"
    ):
        await asyncio.sleep(1.05)
    board = await _board(session, litellm, production, error)
    await audit.append(
        session,
        actor,
        "routing.project",
        "routing",
        str(event.id),
        after={"state": board.state, "differences": board.differences, "issues": board.issues},
    )
    await session.commit()
    return board


class InferenceSample(BaseModel):
    protocol: Literal["openai", "anthropic", "google"]
    model: str = Field(default="", max_length=128)
    prompt: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    system: str = Field(default="", max_length=500)
    stop: str = Field(default="", max_length=80)
    temperature: float = Field(allow_inf_nan=False)
    output: int = Field(ge=0, le=1000000, strict=True)
    stream: bool
    mode: Literal["text", "tool", "schema"]


class InferencePreview(BaseModel):
    path: str
    fields: list[str]
    candidates: list[str]
    estimate: int
    context: int | None
    output: int | None
    streaming: bool


@router.post("/preflight")
async def preflight(sample: InferenceSample, session: SessionDep) -> InferencePreview:
    """使用网关同一份参数约束离线预检，不触发模型、工具、留存或计费。"""
    policy = next((v.policy for v in await _history(session)), RoutingPolicy())
    matches = [
        d
        for d in await _deployments(session)
        if d.ready and d.model == sample.model and d.kind.mode == "chat"
    ]
    if sample.model and not matches:
        raise HTTPException(400, "找不到已同步的公开对话模型，请重新核对渠道")
    context = min((d.context for d in matches if d.context is not None), default=None)
    candidates = [f"{d.name} · {d.provider.value}" for d in matches]
    if sample.protocol == "google":
        if sample.mode != "text" or sample.stream:
            raise HTTPException(400, "Google 原生入口仅支持非流式文本")
        config: dict[str, Any] = {"temperature": sample.temperature}
        if sample.output:
            config["maxOutputTokens"] = sample.output
        if sample.stop:
            config["stopSequences"] = [sample.stop]
        native: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": sample.prompt}]}],
            "generationConfig": config,
        }
        if sample.system:
            native["systemInstruction"] = {"parts": [{"text": sample.system}]}
        try:
            normalize_google(native, policy.admission.default_output)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        estimate = estimate_tokens(sample.system + sample.prompt) + native["max_output_tokens"]
        if context and estimate > context:
            raise HTTPException(
                400, f"预计约 {estimate} Token，超过上下文窗口 {context}，请缩短输入或输出"
            )
        return InferencePreview(
            path=f"/v1beta/models/{sample.model or 'sample'}:generateContent",
            fields=[k for k in native if k not in ("input", "max_output_tokens")] + list(config),
            estimate=estimate,
            context=context,
            output=native["max_output_tokens"],
            streaming=False,
            candidates=candidates,
        )
    anthropic = sample.protocol == "anthropic"
    messages = [{"role": "user", "content": sample.prompt}]
    data: dict[str, Any] = {
        "model": sample.model or "sample",
        "messages": messages,
        "temperature": sample.temperature,
        "stream": sample.stream,
    }
    if sample.output:
        data["max_tokens"] = sample.output
    if sample.system:
        if anthropic:
            data["system"] = sample.system
        else:
            messages.insert(0, {"role": "system", "content": sample.system})
    if sample.stop:
        data["stop_sequences" if anthropic else "stop"] = [sample.stop]
    schema = {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
        "additionalProperties": False,
    }
    if sample.mode == "tool":
        if anthropic:
            data["tools"] = [{"name": "weather", "input_schema": schema}]
            data["tool_choice"] = {"type": "tool", "name": "weather"}
        else:
            data["tools"] = [
                {"type": "function", "function": {"name": "weather", "parameters": schema}}
            ]
            data["tool_choice"] = {"type": "function", "function": {"name": "weather"}}
    if sample.mode == "schema":
        if anthropic:
            data["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
        else:
            data["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "location", "schema": schema},
            }
    try:
        normalize_chat(
            data, "messages" if anthropic else "acompletion", policy.admission.default_output
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if anthropic and not data.get("max_tokens"):
        raise HTTPException(400, "Anthropic 消息接口需要输出上限，请填写正整数")
    estimate = estimate_tokens(sample.system + sample.prompt) + (data.get("max_tokens") or 0)
    if sample.mode != "text":
        estimate += estimate_tokens(str(schema))
    if context and estimate > context:
        raise HTTPException(
            400, f"预计约 {estimate} Token，超过上下文窗口 {context}，请缩短输入或输出"
        )
    return InferencePreview(
        path="/v1/messages" if anthropic else "/v1/chat/completions",
        fields=list(data.keys()),
        estimate=estimate,
        context=context,
        output=data.get("max_tokens"),
        streaming=data["stream"],
        candidates=candidates,
    )
