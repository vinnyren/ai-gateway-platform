"""仅允许将已投影的公开模型组成路由。控制面不接受透传 YAML、地址或凭据。"""

from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts.admission import AdmissionLimits
from gw_contracts.cost_routing import CostPlan
from gw_contracts.routing import ADVANCED_CACHE, CACHE_PREFIX, cache_params, fingerprint
from gw_domain.catalog import ComplianceLevel, ModelKind, Provider
from portal_api.key_rules import KeyRules
from portal_api.models import Channel, ChannelStatus

Strategy = Literal[
    "simple-shuffle",
    "least-busy",
    "latency-based-routing",
    "cost-based-routing",
    "usage-based-routing",
    "usage-based-routing-v2",
]
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")]


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class RouteGroup(Rule):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,62}$")
    strategy: Strategy | Literal["priority"]
    members: list[Name] = Field(min_length=1, max_length=32)


class RouteFallback(Rule):
    kind: Literal["fallbacks", "context_window_fallbacks", "content_policy_fallbacks"]
    source: Name
    targets: list[Name] = Field(min_length=1, max_length=5)


class RouteRetry(Rule):
    model: Name | None
    error: Literal[
        "TimeoutErrorRetries",
        "RateLimitErrorRetries",
        "InternalServerErrorRetries",
        "ServiceUnavailableErrorRetries",
        "ContentPolicyViolationErrorRetries",
        "BadRequestErrorRetries",
        "AuthenticationErrorRetries",
        "NotFoundErrorRetries",
        "DefaultRetries",
    ]
    count: int = Field(ge=0, le=5, strict=True)


class RouteBudget(Rule):
    provider: Provider
    daily: float = Field(gt=0, le=1000000000, strict=True)


class RouteDeployment(BaseModel):
    name: str
    model: str
    provider: Provider
    kind: ModelKind
    order: int
    weight: int
    rpm: int | None
    tpm: int | None
    context: int | None
    ready: bool
    cooldown: bool | None
    health: Literal["healthy", "unhealthy", "partial"] | None = None
    health_at: datetime | None = None
    updated_at: datetime | None = None


Borrower = Literal["team", "key", "customer_organization"]
CachePlan = Literal["none", "s3", "gcs", "redis-semantic", "valkey-semantic", "qdrant-semantic"]


class RoutingPolicy(Rule):
    admission: AdmissionLimits = Field(default_factory=AdmissionLimits)
    cost_plan: CostPlan = Field(default_factory=CostPlan)
    key_rules: KeyRules = Field(default_factory=KeyRules)
    strategy: Strategy = "simple-shuffle"
    latency_percent: int = Field(default=0, ge=0, le=100, strict=True)
    retries: int = Field(default=2, ge=0, le=5, strict=True)
    retry_after: int = Field(default=0, ge=0, le=60, strict=True)
    timeout: int = Field(default=120, ge=1, le=600, strict=True)
    allowed_fails: int = Field(default=3, ge=0, le=100, strict=True)
    cooldown: int = Field(default=5, ge=1, le=3600, strict=True)
    sticky: bool = False
    weighted: bool = False
    enforce_limits: bool = True
    groups: list[RouteGroup] = Field(default_factory=list, max_length=64)
    fallback: list[RouteFallback] = Field(default_factory=list, max_length=128)
    retry_rules: list[RouteRetry] = Field(default_factory=list, max_length=128)
    budgets: list[RouteBudget] = Field(default_factory=list, max_length=32)
    cache: Literal[
        "off", "local", "redis", "s3", "gcs", "redis-semantic", "valkey-semantic", "qdrant-semantic"
    ] = "off"
    cache_ttl: int = Field(default=300, ge=1, le=86400, strict=True)

    global_limit: int = Field(default=0, ge=0, le=1000000, strict=True)
    dynamic: bool = False
    saturation: int = Field(default=50, ge=1, le=100, strict=True)
    borrow: list[Borrower] = Field(default_factory=list, max_length=3)
    split: list[Borrower] = Field(default_factory=list, max_length=3)
    multiple: float = Field(default=1.5, ge=1, le=20, strict=True)
    cache_plan: CachePlan = "none"
    similarity: int = Field(default=85, ge=70, le=100, strict=True)

    def dynamic_settings(self) -> dict[str, Any]:
        return {
            "default_priority": 0.25,
            "saturation_threshold": self.saturation / 100 if self.dynamic else 0.5,
            "saturation_check_cache_ttl": 60,
            "model_limit_borrowing_config": {
                "borrow_idle_capacity": self.borrow if self.dynamic else [],
                "max_borrow_multiple": self.multiple if self.dynamic and self.borrow else None,
            },
            "priority_class_share_config": {
                "split_equally_among_active": self.split if self.dynamic else []
            },
        }

    def check(self, deployments: list[RouteDeployment], *, production: bool = False) -> None:
        if max(self.admission.first_token_ms, self.admission.connect_ms) > self.timeout * 1000:
            raise ValueError("连接或首包时限不能超过请求总超时")
        if 0 < self.admission.first_token_ms < self.admission.connect_ms:
            raise ValueError("首包时限包含连接时间，不能小于连接时限")
        if self.strategy == "cost-based-routing":
            ratings = {r.channel: r.quality for r in self.cost_plan.channels}
            if len(ratings) != len(self.cost_plan.channels):
                raise ValueError("成本策略不能重复登记同一渠道")
            if set(ratings) - {d.name for d in deployments if d.ready}:
                raise ValueError("成本策略引用了未同步渠道")
            priorities: set[int] = set()
            for cost_rule in self.cost_plan.rules:
                if len(cost_rule.tags) != len(set(cost_rule.tags)):
                    raise ValueError("同一条规则的令牌标签不能重复")
                if cost_rule.priority in priorities:
                    raise ValueError("选路规则优先级不可重复")
                priorities.add(cost_rule.priority)
                if cost_rule.remaining_below and not (
                    self.admission.projects or self.admission.ceilings
                ):
                    raise ValueError("使用剩余预算条件前需先登记内控项目日预算")
                eligible = {
                    d.name
                    for d in deployments
                    if d.ready
                    and d.model == cost_rule.model
                    and ratings.get(d.name, 0) >= self.cost_plan.floor
                }
                if (
                    len(set(cost_rule.targets)) != len(cost_rule.targets)
                    or not set(cost_rule.targets) <= eligible
                ):
                    raise ValueError("规则目标须为此模型已同步、质量达标的渠道，不能重复")
            for name in {d.model for d in deployments if d.ready}:
                if not any(
                    d.model == name and d.ready and ratings.get(d.name, 0) >= self.cost_plan.floor
                    for d in deployments
                ):
                    raise ValueError(f"模型 {name} 没有满足质量底线的渠道")
        if production and any(
            strategy.startswith("usage-based-routing")
            for strategy in (self.strategy, *(g.strategy for g in self.groups))
        ):
            raise ValueError("生产环境禁止按用量路由，请更换默认策略或组内策略")
        if self.cache in ADVANCED_CACHE and self.cache != self.cache_plan:
            raise ValueError("高级缓存必须先选择相同的目标后端并核对隔离设置")
        if any(len(set(items)) != len(items) for items in (self.borrow, self.split)):
            raise ValueError("动态分摊与超借主体不可重复")
        if self.dynamic and not any(d.ready and (d.rpm or d.tpm) for d in deployments):
            raise ValueError("动态分配需要至少一个已同步且配置了 RPM 或 TPM 的渠道")
        models = {d.model for d in deployments}
        models -= {d.model for d in deployments if not d.ready}
        # 跨模型只对对话开放。向量空间、维度、重排语义不可由同名同类型推断等价。
        chat = models - {d.model for d in deployments if d.kind.mode != "chat"}
        taken = (
            models | {d.name for d in deployments} | {"default", "gw-public", "internal-experiment"}
        )
        claimed: set[str] = set()
        for g in self.groups:
            if g.name in taken or g.name.startswith("sk-"):
                raise ValueError("组名重复或与模型、渠道、保留名冲突")
            taken.add(g.name)
            if not set(g.members) <= chat or len(set(g.members)) != len(g.members):
                raise ValueError("组成员必须是已同步且不重复的公开对话模型")
            if g.strategy != "priority":
                if claimed.intersection(g.members):
                    raise ValueError("同一模型只能加入一个非优先级组")
                claimed.update(g.members)
        for name, target in self.admission.chat_aliases.items():
            group = next((g for g in self.groups if g.name == name), None)
            if not group or group.strategy != "priority" or target != group.members[0]:
                raise ValueError("对话别名只能指向当前优先级分组的首选模型")
            fallbacks = next(
                (f.targets for f in self.fallback if f.source == target and f.kind == "fallbacks"),
                [],
            )
            if group.members[1:] != fallbacks:
                raise ValueError("启用对话别名前，请按成员顺序为首选模型配置一致的常规降级链")
        if self.sticky and "usage-based-routing" in (
            self.strategy,
            *(g.strategy for g in self.groups),
        ):
            raise ValueError("用量路由 v1 不支持会话亲和，请改用 v2")
        if self.weighted and self.strategy != "simple-shuffle":
            raise ValueError("加权切换需使用默认加权随机策略")
        graph: TopologicalSorter[str] = TopologicalSorter()
        pairs: set[tuple[str, str]] = set()
        for rule in self.fallback:
            if rule.source not in chat or not set(rule.targets) <= chat:
                raise ValueError("降级两端必须是已同步的公开对话模型")
            if len(set(rule.targets)) != len(rule.targets) or (rule.kind, rule.source) in pairs:
                raise ValueError("同类降级的来源和目标不能重复")
            pairs.add((rule.kind, rule.source))
            graph.add(rule.source, *rule.targets)
        try:
            graph.prepare()
        except CycleError as exc:
            raise ValueError("降级路径不能自指或形成环路") from exc
        if any(
            r.count
            and r.error
            in {
                "BadRequestErrorRetries",
                "AuthenticationErrorRetries",
                "NotFoundErrorRetries",
                "ContentPolicyViolationErrorRetries",
            }
            for r in self.retry_rules
        ):
            raise ValueError("参数、鉴权、资源不存在和内容拦截不可重试，请将次数设为 0")
        if len({(r.model, r.error) for r in self.retry_rules}) != len(self.retry_rules):
            raise ValueError("同一模型的异常重试规则重复")
        if any(r.model is not None and r.model not in models for r in self.retry_rules):
            raise ValueError("重试规则引用了不可用模型")
        providers = {b.provider for b in self.budgets}
        if len(providers) != len(self.budgets) or not providers <= {
            d.provider for d in deployments if d.ready
        }:
            raise ValueError("供应商重复或未接入")

    def native(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "routing_strategy": self.strategy,
            "routing_strategy_args": {"lowest_latency_buffer": self.latency_percent / 100}
            if self.strategy == "latency-based-routing"
            else {"gw_cost": self.cost_plan.model_dump(mode="json")}
            if self.strategy == "cost-based-routing"
            else {},
            "num_retries": self.retries,
            "timeout": self.timeout,
            "retry_after": self.retry_after,
            "allowed_fails": self.allowed_fails,
            "cooldown_time": self.cooldown,
            "enable_weighted_failover": self.weighted,
            "optional_pre_call_checks": [
                key
                for key, enabled in (
                    ("session_affinity", self.sticky),
                    ("enforce_model_rate_limits", self.enforce_limits),
                )
                if enabled
            ],
            "provider_budget_config": {
                b.provider.value: {"budget_limit": b.daily, "time_period": "1d"}
                for b in self.budgets
            },
            "routing_groups": [],
            "retry_policy": {},
            "model_group_retry_policy": {},
            "fallbacks": [],
            "context_window_fallbacks": [],
            "content_policy_fallbacks": [],
        }
        if self.admission != AdmissionLimits():
            result["routing_strategy_args"]["gw_limits"] = self.admission.runtime()
        for group in self.groups:
            entry: dict[str, Any] = {
                "group_name": group.name,
                "routing_strategy": group.strategy,
                "models": group.members,
            }
            if group.strategy == "priority":
                entry["model_priorities"] = {m: i for i, m in enumerate(group.members, 1)}
            result["routing_groups"].append(entry)
        for f in self.fallback:
            result[f.kind].append({f.source: f.targets})
        for retry in self.retry_rules:
            scope = (
                result["retry_policy"]
                if retry.model is None
                else result["model_group_retry_policy"].setdefault(retry.model, {})
            )
            scope[retry.error] = retry.count
        return result

    def cache_settings(
        self, revision: int, profiles: dict[str, dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        extra = {}
        namespace = f"{CACHE_PREFIX}{revision}"
        if self.cache in ADVANCED_CACHE:
            profile = (profiles or {}).get(self.cache)
            if not profile:
                raise ValueError("部署未批准目标缓存")
            extra = cache_params(self.cache, profile, self.similarity)
            namespace += "-" + fingerprint(profile)[:16]
        return {
            **extra,
            "type": self.cache if self.cache != "off" else "local",
            "mode": "default_off",
            "ttl": self.cache_ttl,
            "max_messages": 1,
            "namespace": namespace,
            "supported_call_types": ["acompletion"] if self.cache != "off" else [],
        }


async def deployments(
    session: AsyncSession, *, internal: set[str] | None = None
) -> list[RouteDeployment]:
    boundary = (
        (Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT)
        & ~Channel.model.startswith("exp/")
        if internal is None
        else (Channel.compliance_level == ComplianceLevel.INTERNAL_EXPERIMENT)
        & Channel.name.in_(internal)
    )
    rows = await session.scalars(
        select(Channel)
        .where(
            Channel.status == ChannelStatus.ACTIVE,
            boundary,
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
            updated_at=c.updated_at,
        )
        for c in rows
    ]
