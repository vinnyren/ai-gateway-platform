"""全局路由策略。以审计链上的不可变修订为准，写入和回读失败都允许重试。"""

import asyncio
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from gw_contracts.routing import (
    ADVANCED_CACHE,
    CACHE_PREFIX,
    CACHE_STATE,
    RUNTIME_FIELDS,
    cache_profiles,
    fingerprint,
)
from gw_domain.catalog import ComplianceLevel, Provider
from portal_api import audit
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.models import AuditLog, Channel, ChannelStatus
from portal_api.routing_policy import RouteDeployment, RoutingPolicy, Rule


async def _read(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "integration", "read")


router = APIRouter(prefix="/api/v1/routing", dependencies=[Depends(_read)])
REVISION = "routing.revision"
HISTORY = select(AuditLog).where(AuditLog.action == REVISION).order_by(AuditLog.id.desc())


class RoutingChange(Rule):
    previous: int = Field(ge=0)
    observed: str = Field(pattern="^[a-f0-9]{64}$")
    policy: RoutingPolicy | None = None
    restore: int | None = Field(default=None, gt=0)
    note: str = Field(min_length=1, max_length=300, pattern=r"\S")

    @model_validator(mode="after")
    def exactly_one(self) -> "RoutingChange":
        if (self.policy is None) == (self.restore is None):
            raise ValueError("请选择发布策略或恢复历史版本")
        return self


class RoutingVersion(BaseModel):
    revision: int
    actor: str
    note: str
    at: datetime
    policy: RoutingPolicy


class RouteSpend(BaseModel):
    provider: Provider
    daily: float
    spend: float
    reset_at: str | None


class RoutingBoard(BaseModel):
    revision: int
    observed: str
    policy: RoutingPolicy
    history: list[RoutingVersion]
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
            note=r.note or "",
            at=r.occurred_at,
            policy=RoutingPolicy.model_validate(r.after),
        )
        for r in rows
    ]


async def _deployments(session: AsyncSession) -> list[RouteDeployment]:
    rows = await session.scalars(
        select(Channel)
        .where(
            Channel.status == ChannelStatus.ACTIVE,
            Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
            ~Channel.model.startswith("exp/"),
        )
        .order_by(Channel.model, Channel.priority, Channel.name)
    )
    return [
        RouteDeployment(
            name=c.name,
            model=c.model,
            kind=c.model_kind,
            order=c.priority + 1,
            weight=c.weight,
            provider=Provider.OPENAI if c.provider == Provider.OPENAI_COMPATIBLE else c.provider,
            rpm=c.rpm,
            tpm=c.tpm,
            context=c.context_tokens,
            ready=c.projected_at is not None and c.projection_error is None,
            cooldown=None,
        )
        for c in rows
    ]


async def _fetch(admin: LiteLLMAdmin, path: str) -> dict[str, Any] | None:
    try:
        data = await admin._call("GET", path)
        return data if isinstance(data, dict) else None
    except (LiteLLMAdminError, ValueError):
        return None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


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
        if not self.router or not self.source:
            self.issues.append("无法读取网关路由配置")
        if not isinstance((cache_info or {}).get("current_values"), dict):
            self.issues.append("无法读取响应缓存配置")
        if not _mapping(self.runtime.get("fields")):
            self.issues.append("未取得进程回读，请核对网关扩展版本和管理凭据")
        elif self.runtime.get("preflight") is not True:
            self.issues.append("调用前检查未开启，请核对部署配置")

    @property
    def observed(self) -> str:
        return fingerprint(
            [
                {k: self.router.get(k) for k in RoutingPolicy().native()},
                {k: self.cache.get(k) for k in RoutingPolicy().cache_settings(0)},
                self.profiles,
                self.runtime.get("global_limit"),
                self.runtime.get("dynamic_settings"),
            ]
        )

    @property
    def managed_cache(self) -> bool:
        return str(self.cache.get("namespace", "")).startswith(CACHE_PREFIX)

    def check(self, change: RoutingChange, policy: RoutingPolicy) -> None:
        if self.issues:
            raise HTTPException(503, "、".join(self.issues))
        if change.observed != self.observed:
            raise HTTPException(409, "网关配置已在外部变更，请刷新核对后再发布")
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


async def _board(
    session: AsyncSession, admin: LiteLLMAdmin, error: str | None = None
) -> RoutingBoard:
    history = await _history(session)
    latest = history[0] if history else None
    policy = latest.policy if latest else RoutingPolicy()
    observed = await _readback(admin)
    issues = observed.issues
    if observed.runtime.get("global_limit") and observed.runtime.get("in_flight") is None:
        issues.append("无法读取全局并发计数，请检查网关 Valkey")
    if error:
        issues.append(error)
    diff = observed.differences(policy, latest.revision) if latest else []
    deployments = await _deployments(session)
    cooldowns = observed.runtime.get("cooldowns")
    if isinstance(cooldowns, list):
        for d in deployments:
            d.cooldown = d.name in cooldowns
    try:
        policy.check(deployments)
    except ValueError as exc:
        issues.append(str(exc))
    spend: list[RouteSpend] = []
    if policy.budgets or observed.runtime.get("budget_active"):
        budgets = await _fetch(admin, "/provider/budgets")
        providers = _mapping((budgets or {}).get("providers"))
        if budgets is None:
            issues.append("供应商预算尚未加载，请等待同步后核对")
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
    return RoutingBoard(
        revision=latest.revision if latest else 0,
        observed=observed.observed,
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


@router.get("")
async def routing_state(session: SessionDep, litellm: LiteLLMDep) -> RoutingBoard:
    return await _board(session, litellm)


@router.put("")
async def publish_routing(
    body: RoutingChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> RoutingBoard:
    await require(request, session, principal, None, "integration", "manage")
    lock = text("SELECT pg_advisory_xact_lock(hashtext('portal.routing'))")
    await session.execute(lock)
    history = await _history(session)
    if (history[0].revision if history else 0) != body.previous:
        raise HTTPException(409, "版本已变更，请刷新并核对")
    policy = body.policy or next((v.policy for v in history if v.revision == body.restore), None)
    if policy is None:
        raise HTTPException(404, "版本不存在或已超出可恢复范围")
    try:
        policy.check(await _deployments(session))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    remote = await _readback(litellm)
    remote.check(body, policy)
    if policy.cache == "redis":
        try:
            result = await litellm._call(
                "POST", "/cache/settings/test", json={"cache_settings": {"type": "redis"}}
            )
        except (LiteLLMAdminError, ValueError):
            result = None
        if _mapping(result).get("status") != "success":
            raise HTTPException(503, "响应缓存连接测试失败")
    event = await audit.append(
        session,
        actor,
        REVISION,
        "routing",
        "global",
        before={"previous": body.previous, "restore": body.restore},
        after=policy.model_dump(mode="json"),
        note=body.note,
    )
    # 先提交期望值。第二次取锁后若已被新版本取代，禁止把旧配置覆盖到网关。
    await session.commit()
    await session.execute(lock)
    if (await _history(session))[0].revision != event.id:
        raise HTTPException(409, "发布已被新版本取代")
    error = None
    try:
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
        if policy.cache != "off" or remote.managed_cache:
            await litellm._call(
                "POST",
                "/cache/settings",
                json={"cache_settings": policy.cache_settings(event.id, remote.profiles)},
            )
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
    board = await _board(session, litellm, error)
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
