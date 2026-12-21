"""内控项目日预算。每次部署按输入上界、显式输出上限和投影成本预留。"""

import asyncio
import json
import logging
import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from gateway_ext.billing import _prompt_bytes, _reject
from gateway_ext.publisher import _shared_client
from gw_contracts.admission import AdmissionLimits
from gw_contracts.governance import TEAM_SIGNALS, Ceiling

logger = logging.getLogger(__name__)
# 先验证全部计数器，再写入。每次尝试的结算只修改原周期，重复回调无副作用。
_RESERVE = """
for i,key in ipairs(KEYS) do
    local spent=tonumber(redis.call('HGET',key,'spent') or '0')
    if not spent or spent<0 or spent~=math.floor(spent) then return -1 end
    if redis.call('HEXISTS',key,ARGV[1])==0 and spent+tonumber(ARGV[2])>tonumber(ARGV[2*i+1]) then
        return i
    end
end
for i,key in ipairs(KEYS) do
    if redis.call('HSETNX',key,ARGV[1],ARGV[2])==1 then
        redis.call('HINCRBY',key,'spent',ARGV[2])
        redis.call('EXPIRE',key,ARGV[2*i+2])
    end
end
return 0
"""
_SETTLE = """
for i,key in ipairs(KEYS) do
    local prev=redis.call('HGET',key,ARGV[1])
    if prev then
        redis.call('HINCRBY',key,'spent',tonumber(ARGV[2])-tonumber(prev))
        redis.call('HDEL',key,ARGV[1])
        local settled = redis.call('HINCRBY',key,'settled',ARGV[2])
        local item = ARGV[i+4]
        if item and item ~= '' then
            local cap = cjson.decode(item)
            for _,pct in ipairs(cap[2]) do
                if settled*100 >= pct*cap[1]
                   and redis.call('HSETNX',key,'warn:'..pct,1)==1 then
                    redis.call('XADD',ARGV[3],'MAXLEN','~',10000,'*',
                        'team',ARGV[4],'kind','threshold','percent',pct,
                        'spent',settled,'limit',cap[1],'period',key)
                end
            end
        end
    end
end
return 1
"""


_SWITCH = """
local old = redis.call('GET',KEYS[1]) or ''
if old ~= ARGV[1] then
    if ARGV[1] == '' then redis.call('DEL',KEYS[1])
    else redis.call('SET',KEYS[1],ARGV[1],'EX',2678400) end
    redis.call('XADD',ARGV[2],'MAXLEN','~',10000,'*',
        'team',ARGV[3],'kind',ARGV[1]=='' and 'restored' or 'downgraded',
        'model',ARGV[4],'channel',ARGV[5],'request',ARGV[6],
        'percent',ARGV[7],'priority',ARGV[1]=='' and old or ARGV[1])
end
return 1
"""


def _rate(params: dict[str, Any], *fields: str) -> Decimal:
    if params.get(fields[0]) is None:
        raise _reject(503, "project_cost_unknown", "项目预算无法核验，渠道尚未同步合同价")
    prices = [v for k in fields if (v := params.get(k)) is not None]
    if not all(isinstance(v, int | float) and v >= 0 and math.isfinite(v) for v in prices):
        raise _reject(503, "project_cost_unknown", "渠道报价不可用")
    return Decimal(str(max(prices))) * 1_000_000


@dataclass
class ProjectBudget:
    key: str
    limit: int
    inputs: int
    outputs: int
    quotes: dict[str, dict[str, Any]]
    tiers: tuple[Ceiling, ...] = ()
    settled_keys: tuple[str, ...] = ()
    hold: tuple[str, str, Decimal, Decimal] | None = None

    pending_transition: tuple[str, str, str, int, int | None] | None = None
    token_id: str = ""
    team_id: str = ""

    async def transition(
        self, model: str, channel: str, request_id: str, remaining: int, priority: int | None
    ) -> None:
        if not self.team_id or not self.token_id:
            return
        key = f"gw:budget:routing:{self.team_id}:{self.token_id}:{model}"
        try:
            async with asyncio.timeout(0.15):
                await _shared_client().eval(
                    _SWITCH,
                    1,
                    key,
                    str(priority or ""),
                    TEAM_SIGNALS,
                    self.team_id,
                    model,
                    channel,
                    request_id,
                    str(remaining),
                )
        except Exception:
            logger.warning("budget route notification unavailable")

    @classmethod
    def begin(
        cls, auth: Any, router: Any, data: dict[str, Any], limits: AdmissionLimits, input_only: bool
    ) -> "ProjectBudget | None":
        key = getattr(auth, "metadata", None)
        if not isinstance(key, dict) or key.get("kind") != "internal":
            return None
        if limits.require_project and not key.get("project_id"):
            raise _reject(403, "attribution_required", "令牌尚未归属项目，请联系部门管理员")
        project = str(key.get("project_id") or "")
        subjects = {
            "team": key.get("department_id"),
            "project": project,
            "key": key.get("token_id"),
        }
        tiers = tuple(
            c
            for c in limits.ceilings
            if c.level == "organization" or str(c.subject) == subjects.get(c.level)
        )

        limit = next(
            (item.daily_micros for item in limits.projects if str(item.project) == project), None
        )
        if limit is None and not tiers:
            return None
        output = next(
            (
                n
                for k in ("max_tokens", "max_completion_tokens", "max_output_tokens")
                if type(n := data.get(k)) is int and n > 0
            ),
            0,
        )
        if not input_only and not output:
            raise _reject(400, "project_output_required", "项目预算要求指定输出 Token 上限")
        model = str(data.get("model") or "")
        if not router or not model:
            raise _reject(503, "project_cost_unknown", "项目预算无法匹配模型")
        registry = router.registry()
        deployments = registry.deployments(model_name=model) or registry.deployments(
            model_name=model, source="routing_groups"
        )
        quotes = {
            str(d["model_info"]["id"]): d["litellm_params"]
            for d in deployments or []
            if (d.get("model_info") or {}).get("gw_model_kind")
        }
        if not quotes:
            raise _reject(503, "project_cost_unknown", "项目预算无法核验部署报价")
        return cls(
            f"gw:project:daily:{project}",
            limit or 0,
            _prompt_bytes(data),
            0 if input_only else output * (data.get("n") or 1),
            quotes,
            tiers,
            token_id=str(key.get("token_id") or ""),
            team_id=str(key.get("department_id") or ""),
        )

    def buckets(self, now: datetime) -> list[tuple[str, int, int]]:
        old = (
            [(self.key + ":" + str((int(now.timestamp()) + 28800) // 86400), self.limit, 172800)]
            if self.limit
            else []
        )
        return old + [(c.key(now), c.micros, c.ttl) for c in self.tiers]

    async def remaining(self) -> int | None:
        try:
            async with asyncio.timeout(0.15):
                cache = _shared_client()
                now = datetime.fromtimestamp(int((await cache.time())[0]), UTC)
                buckets = self.buckets(now)
                used = await asyncio.gather(*(cache.hget(k, "spent") for k, _, _ in buckets))
                return min(
                    max(0, (limit - int(amount or 0)) * 100 // limit)
                    for (_, limit, _), amount in zip(buckets, used, strict=True)
                )
        except Exception:
            logger.warning("project routing balance unavailable")
            return None

    async def reserve(self, kwargs: dict[str, Any]) -> None:
        self.hold = None
        params = self.quotes.get(str((kwargs.get("model_info") or {}).get("id")), {})
        incoming = _rate(
            params,
            "input_cost_per_token",
            "cache_creation_input_token_cost",
            "cache_read_input_token_cost",
        )
        outgoing = (
            _rate(params, "output_cost_per_token", "output_cost_per_reasoning_token")
            if self.outputs
            else Decimal(0)
        )
        amount = math.ceil(self.inputs * incoming + self.outputs * outgoing)
        item = uuid.uuid4().hex
        try:
            async with asyncio.timeout(0.5):
                cache = _shared_client()
                now = datetime.fromtimestamp(int((await cache.time())[0]), UTC)
                rows = self.buckets(now)
                keys = tuple(k for k, _, _ in rows)
                args = [str(v) for _, cap, ttl in rows for v in (cap, ttl)]
                blocked = int(
                    await cache.eval(_RESERVE, len(keys), *keys, item, str(amount), *args)
                )
                if blocked < 0:
                    raise ValueError("预算计数异常")
        except Exception as exc:
            raise _reject(503, "project_budget_unavailable", "预算服务暂不可用") from exc
        if blocked:
            levels = (["project"] if self.limit else []) + [c.level for c in self.tiers]
            label = {"organization": "组织", "team": "团队", "project": "项目", "key": "令牌"}[
                levels[blocked - 1]
            ]
            raise _reject(
                402, "project_budget_exceeded", label + "预算不足，请调整输出上限或申请调额"
            )
        self.settled_keys = keys
        self.hold = (keys[0], item, incoming, outgoing)
        # 两个节点可能分批收到调额。未通过预留的候选渠道不构成实际降档或恢复。
        if self.pending_transition and self.pending_transition[1] == (
            kwargs.get("model_info") or {}
        ).get("id"):
            await self.transition(*self.pending_transition)
            self.pending_transition = None

    async def settle(self, response: Any) -> None:
        usage = getattr(response, "usage", None)
        if self.hold is None or usage is None:
            return
        raw = usage.model_dump() if hasattr(usage, "model_dump") else usage
        if not isinstance(raw, dict):
            return
        inputs = raw.get("prompt_tokens", raw.get("input_tokens"))
        outputs = raw.get(
            "completion_tokens", raw.get("output_tokens", 0 if not self.outputs else None)
        )
        if (
            type(inputs) is not int
            or type(outputs) is not int
            or inputs < 0
            or outputs < 0
            or inputs + outputs == 0
        ):
            return
        _, item, incoming, outgoing = self.hold
        amount = math.ceil(inputs * incoming + outputs * outgoing)
        try:
            async with asyncio.timeout(0.5):
                args = [TEAM_SIGNALS, self.team_id]
                if self.limit:
                    args.append("")
                args.extend(
                    json.dumps([c.micros, c.thresholds]) if c.level == "team" else ""
                    for c in self.tiers
                )
                await _shared_client().eval(
                    _SETTLE, len(self.settled_keys), *self.settled_keys, item, str(amount), *args
                )
            self.hold = None
        except Exception:
            logger.warning("project usage unavailable; retaining reservation")
