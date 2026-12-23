"""按已投影的合同单价筛选健康渠道。只缩小 Router 授权后的集合，不补充候选。"""

import asyncio
import json
import logging
import math
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from gateway_ext.billing import _reject
from gateway_ext.publisher import _shared_client
from gateway_ext.routing import count_tokens
from gw_contracts.cost_routing import COST_PREFIX, CostCandidate, CostDecision, CostPlan, Profile

logger = logging.getLogger(__name__)


def _price(params: dict[str, Any], name: str) -> float | None:
    value = params.get(name)
    if isinstance(value, (int, float)) and value >= 0 and math.isfinite(value):
        return float(value)
    return None


@dataclass
class CostFilter:
    plan: CostPlan
    inputs: int
    outputs: int
    selected: str | None = None
    remaining: int | None = None
    budget_rule: int | None = None
    cohort: int = field(default_factory=lambda: secrets.randbelow(100))
    pending: str | None = None
    tags: frozenset[str] = frozenset()
    experiment: int = field(default_factory=lambda: secrets.randbelow(100))
    recent: dict[str, tuple[int, int]] = field(default_factory=dict)

    async def refresh(self, deployments: list[dict[str, Any]]) -> None:
        self.recent.clear()
        if not self.plan.live_retry or not os.environ.get("GATEWAY_VALKEY_URL"):
            return
        channels = [str(d["model_info"]["id"]) for d in deployments]
        minute = int(time.time()) // 60
        try:
            async with asyncio.timeout(0.05):
                async with _shared_client().pipeline(transaction=False) as pipe:
                    for channel in channels:
                        for bucket in (minute - 1, minute):
                            pipe.hmget(f"gw:route:sample:{channel}:{bucket}", ["ok", "fail"])
                    values = await pipe.execute()
            for i, channel in enumerate(channels):
                pairs = values[2 * i : 2 * i + 2]
                good = sum(int(pair[0] or 0) for pair in pairs)
                bad = sum(int(pair[1] or 0) for pair in pairs)
                if good >= 0 and bad >= 0 and good + bad >= 10:
                    self.recent[channel] = (round(100 * bad / (good + bad)), good + bad)
        except Exception:
            self.recent.clear()
            logger.warning("cost samples unavailable")

    def start(self, kwargs: dict[str, Any]) -> None:
        channel = str((kwargs.get("model_info") or {}).get("id") or "")
        self.pending = channel if self.plan.live_retry and channel == self.selected else None

    async def finish(self, exc: Exception | None = None) -> None:
        channel, self.pending = self.pending, None
        if not channel or not os.environ.get("GATEWAY_VALKEY_URL"):
            return
        if exc is not None:
            status = getattr(exc, "status_code", None)
            if not (
                (type(status) is int and (status in (408, 429) or 500 <= status <= 599))
                or isinstance(exc, (TimeoutError, ConnectionError))
            ):
                return
        key = f"gw:route:sample:{channel}:{int(time.time()) // 60}"
        try:
            async with asyncio.timeout(0.05):
                async with _shared_client().pipeline() as pipe:
                    pipe.hincrby(key, "fail" if exc is not None else "ok", 1)
                    pipe.expire(key, 180)
                    await pipe.execute()
        except Exception:
            logger.warning("cost sample write failed")

    @classmethod
    def begin(
        cls, router: Any, data: dict[str, Any], default_output: int, auth: Any = None
    ) -> "CostFilter | None":
        if not router:
            return None
        settings = router.settings().as_dict()
        if (
            not isinstance(settings, dict)
            or settings.get("routing_strategy") != "cost-based-routing"
        ):
            return None
        args = settings.get("routing_strategy_args") or {}
        try:
            plan = CostPlan.model_validate(args.get("gw_cost", {}))
        except ValueError as exc:
            raise _reject(503, "routing_unavailable", "成本策略配置异常，请联系管理员") from exc
        model = data.get("model") or ""
        inputs = count_tokens(model, messages=data.get("messages")) if data.get("messages") else 0
        for key in ("system", "tools", "prompt", "instructions", "input", "documents", "query"):
            if key in data:
                inputs += count_tokens(
                    model, text=json.dumps(data[key], ensure_ascii=False, default=str)
                )
        outputs = next(
            (
                n
                for k in ("max_tokens", "max_completion_tokens", "max_output_tokens")
                if type(n := data.get(k)) is int and n > 0
            ),
            default_output,
        )
        count = data.get("n")
        # 仅采用门户签发令牌上的已验证标签，不采信用户请求体中的自报标签。
        meta = getattr(auth, "metadata", None)
        policy = meta.get("portal_policy") if isinstance(meta, dict) else None
        tags = policy.get("tags", []) if isinstance(policy, dict) else []
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise _reject(403, "invalid_routing_tags", "请联系管理员核对令牌标签")
        from gateway_ext.media_meter import units

        if quantity := units(data):
            return cls(plan, quantity, 0, tags=frozenset(tags))
        return cls(
            plan, inputs, outputs * (count if type(count) is int else 1), tags=frozenset(tags)
        )

    def choose(
        self, model: str, deployments: list[dict[str, Any]], failed: set[str]
    ) -> CostDecision:
        ratings = {c.channel: c for c in self.plan.channels}
        candidates: list[CostCandidate] = []
        ranking: list[tuple[float, str]] = []
        for item in deployments:
            info, params = item["model_info"], item["litellm_params"]
            channel = str(info["id"])
            rating = ratings.get(channel)
            quality = rating.quality if rating else None
            risk, samples = self.recent.get(channel, (rating.retry_percent if rating else 0, 0))
            incoming = _price(params, "input_cost_per_token")
            outgoing = _price(params, "output_cost_per_token")
            score = None
            fixed = info.get("gw_request_cost_micros", 0)
            if (
                incoming is not None
                and (outgoing is not None or self.outputs == 0)
                and type(fixed) is int
                and fixed >= 0
            ):
                variable = (incoming * self.inputs + (outgoing or 0) * self.outputs) * 1_000_000
                score = (variable + fixed) * (1 + risk / 100)
            row = CostCandidate(
                channel=channel,
                quality=quality,
                retry_percent=risk,
                live_samples=samples,
                input_rate=incoming,
                output_rate=outgoing,
                score_micros=score,
                excluded="",
            )
            if (quality or 0) < self.plan.floor:
                row.excluded = "quality"
            elif score is None:
                row.excluded = "unpriced"
            else:
                ranking.append((score, channel))
            candidates.append(row)
        if any(channel not in failed for _, channel in ranking):
            ranking = [(s, c) for s, c in ranking if c not in failed]
            for row in candidates:
                if not row.excluded and row.channel in failed:
                    row.excluded = "failed"

        # 影子或未命中灰度的规则不消耗生产首命中，不能遮蔽低优先级的生效规则。
        def ordered(rows: list[tuple[float, str]], profile: Profile) -> list[tuple[float, str]]:
            if profile == "quality":
                return sorted(
                    rows,
                    key=lambda row: (-(ratings[row[1]].quality if row[1] in ratings else 0), row),
                )
            if profile == "balanced":
                # 每差 1 个质量分给成本增加 1% 惩罚，保留原始估价做上限检查。
                return sorted(
                    rows,
                    key=lambda row: (
                        row[0] * (200 - (ratings[row[1]].quality if row[1] in ratings else 0)),
                        row,
                    ),
                )
            return sorted(rows)

        profile = self.plan.profile
        ceiling = 0
        rule = None
        projected = None
        apply = False
        self.budget_rule = None
        for candidate in sorted(self.plan.rules, key=lambda item: -item.priority):
            if candidate.model != model or self.inputs < candidate.min_inputs:
                continue
            if not self.tags.issuperset(candidate.tags):
                continue
            if candidate.remaining_below and (
                self.remaining is None or self.remaining >= candidate.remaining_below
            ):
                continue
            active = self.cohort < candidate.rollout
            if rule is not None and not active:
                continue
            cap = candidate.max_cost_micros
            viable = [(s, c) for s, c in ranking if not cap or s <= cap]
            restricted = [(s, c) for s, c in viable if c in candidate.targets]
            if not restricted and candidate.action == "prefer":
                restricted = viable
            if rule is None:
                rule = candidate
                apply = active
                scoped = ordered(restricted, candidate.profile or self.plan.profile)
                projected = scoped[0][1] if scoped else None
            if active:
                self.budget_rule = candidate.priority if candidate.remaining_below else None
                profile = candidate.profile or self.plan.profile
                ceiling = cap
                removed = {c for _, c in ranking} - {c for _, c in restricted}
                for row in candidates:
                    if row.channel in removed:
                        row.excluded = (
                            "cost_cap" if cap and (row.score_micros or 0) > cap else "rule"
                        )
                ranking = restricted
                break
        ranked = ordered(ranking, profile)
        exploring = False
        if ranked and not failed and self.experiment < self.plan.explore:
            limit = ranked[0][0] * (100 + self.plan.premium) / 100
            alternates = [row for row in ranked[1:] if row[0] <= limit]
            if alternates:
                ranked = [secrets.choice(alternates)]
                exploring = True
        self.selected = ranked[0][1] if ranked else None
        return CostDecision(
            profile=profile,
            exploring=exploring,
            max_cost_micros=ceiling,
            model=model,
            chosen=self.selected,
            rule_priority=rule.priority if rule else None,
            rule_mode=("applied" if apply else "shadow") if rule else None,
            projected=projected,
            input_tokens=self.inputs,
            output_tokens=self.outputs,
            floor=self.plan.floor,
            candidates=candidates,
        )


async def record(request_id: str, decision: CostDecision) -> None:
    if not os.environ.get("GATEWAY_VALKEY_URL"):
        return
    try:
        # 最后一次选路的估算只用于排障，写入失败不能改变已算出的选择。
        async with asyncio.timeout(0.05):
            await _shared_client().set(
                COST_PREFIX + request_id, decision.model_dump_json(), ex=86400
            )
    except Exception:
        logger.warning("cost diagnostics unavailable request_id=%s", request_id)
