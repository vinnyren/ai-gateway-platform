"""网关配置仿真。使用已投影渠道和近 30 日结算样本，不发送推理请求。"""

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api.models import UsageRecord
from portal_api.routing_policy import RouteDeployment, RoutingPolicy, Rule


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


class RoutingSubmission(Rule):
    simulation_id: int = Field(gt=0, strict=True)


class RoutingDecision(RoutingSubmission):
    note: str = Field(min_length=1, max_length=300, pattern=r"\S")


class RoutingDiff(BaseModel):
    field: str
    before: str
    after: str


class RoutingImpact(BaseModel):
    model: str
    before: list[str]
    after: list[str]
    previous_fallbacks: dict[str, list[str]]
    proposed_fallbacks: dict[str, list[str]]
    affected: bool
    calls: int


class RoutingReport(BaseModel):
    previous: int
    observed: str
    restore: int | None
    policy: RoutingPolicy
    diff: list[RoutingDiff]
    drift: list[str]
    impact: list[RoutingImpact]
    affected_calls: int
    affected_tenants: int


class RoutingSimulation(RoutingReport):
    simulation_id: int
    actor: str
    note: str
    at: datetime


def route_candidates(
    policy: RoutingPolicy, deployments: list[RouteDeployment]
) -> dict[str, list[str]]:
    """只推演候选渠道。保留优先级顺序，不预测并发、成本和随机采样的胜出者。"""
    models: dict[str, list[str]] = defaultdict(list)
    ratings = {row.channel: row.quality for row in policy.cost_plan.channels}
    for deployment in deployments:
        options = models[deployment.model]
        if (
            policy.strategy == "cost-based-routing"
            and ratings.get(deployment.name, 0) < policy.cost_plan.floor
        ):
            continue
        if deployment.ready and not deployment.cooldown:
            options.append(deployment.name)
    for group in policy.groups:
        models[group.name] = [name for member in group.members for name in models.get(member, [])]
    return models


def _fallbacks(
    policy: RoutingPolicy, candidates: dict[str, list[str]]
) -> dict[str, dict[str, list[str]]]:
    """按三个触发条件分别推演后续可选渠道，保留路径顺序，共用下游只访问一次。"""
    graph = {(r.kind, r.source): r.targets for r in policy.fallback}
    result: dict[str, dict[str, list[str]]] = defaultdict(dict)
    for (kind, model), targets in graph.items():
        stack = list(reversed(targets))
        seen: set[str] = set()
        channels = []
        while stack:
            target = stack.pop()
            if target not in seen:
                seen.add(target)
                channels.extend(candidates.get(target, []))
                stack.extend(reversed(graph.get((kind, target), [])))
        result[model][kind] = channels
    return result


def _display(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


async def simulate(
    session: AsyncSession,
    change: RoutingChange,
    before: RoutingPolicy,
    policy: RoutingPolicy,
    deployments: list[RouteDeployment],
    drift: list[str],
) -> RoutingReport:
    old, new = before.model_dump(mode="json"), policy.model_dump(mode="json")
    # 首次接管时门户没有旧版，不能把默认值当成引擎当前值。
    changed = {k for k in new if not change.previous or new[k] != old[k]}
    diff = [
        RoutingDiff(
            field=k,
            before=_display(old[k]) if change.previous else "未接管",
            after=_display(v),
        )
        for k, v in new.items()
        if k in changed
    ]
    original, proposed = (
        route_candidates(before, deployments),
        route_candidates(policy, deployments),
    )
    previous_fallbacks = _fallbacks(before, original)
    proposed_fallbacks = _fallbacks(policy, proposed)
    models = sorted(original.keys() | proposed.keys())
    affected: set[str] = set()
    if drift or changed - {"groups", "fallback", "retry_rules", "budgets"}:
        affected.update(models)
    for plan in (before, policy):
        if "groups" in changed:
            for group in plan.groups:
                affected.add(group.name)
                affected.update(group.members)
        if "fallback" in changed:
            for fallback in plan.fallback:
                affected.add(fallback.source)
                affected.update(fallback.targets)
        if "retry_rules" in changed:
            for rule in plan.retry_rules:
                affected.update([rule.model] if rule.model else models)
        if "budgets" in changed:
            providers = {b.provider for b in plan.budgets}
            affected.update(d.model for d in deployments if d.provider in providers)
    # 成员受影响时，连带的分组入口和上游降级来源也应进入影响范围。
    while True:
        count = len(affected)
        for plan in (before, policy):
            affected.update(f.source for f in plan.fallback if affected.intersection(f.targets))
            affected.update(g.name for g in plan.groups if affected.intersection(g.members))
        if count == len(affected):
            break
    until = datetime.now(UTC)
    window = UsageRecord.occurred_at.between(until - timedelta(days=30), until)
    calls = dict(
        (
            await session.execute(
                select(UsageRecord.model, func.count())
                .where(window, UsageRecord.model.in_(models))
                .group_by(UsageRecord.model)
            )
        ).all()
    )
    tenants = await session.scalar(
        select(func.count(func.distinct(UsageRecord.customer_org_id))).where(
            window, UsageRecord.model.in_(affected.intersection(models))
        )
    )
    return RoutingReport(
        previous=change.previous,
        observed=change.observed,
        restore=change.restore,
        policy=policy,
        diff=diff,
        drift=drift,
        affected_calls=sum(n for m, n in calls.items() if m in affected),
        affected_tenants=tenants or 0,
        impact=[
            RoutingImpact(
                model=m,
                before=original.get(m, []),
                after=proposed.get(m, []),
                previous_fallbacks=previous_fallbacks.get(m, {}),
                proposed_fallbacks=proposed_fallbacks.get(m, {}),
                affected=m in affected,
                calls=calls.get(m, 0),
            )
            for m in models
        ],
    )
