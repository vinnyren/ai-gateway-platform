"""内控项目日预算。每次部署按输入上界、显式输出上限和投影成本预留。"""

import asyncio
import logging
import math
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from gateway_ext.billing import _prompt_bytes, _reject
from gateway_ext.publisher import _shared_client
from gw_contracts.admission import AdmissionLimits

logger = logging.getLogger(__name__)
# Valkey 时钟对齐北京时间。分日总额与幂等标记同键，次日不影响前日流式结算。
_RESERVE = """
local now = tonumber(redis.call('TIME')[1])
local day = math.floor((now + 28800) / 86400)
local key = KEYS[1] .. ':' .. day
if redis.call('HEXISTS', key, ARGV[1]) == 1 then return day end
local spent = tonumber(redis.call('HGET', key, 'spent') or '0')
if spent + tonumber(ARGV[2]) > tonumber(ARGV[3]) then return 0 end
redis.call('HINCRBY', key, 'spent', ARGV[2])
redis.call('HSET', key, ARGV[1], ARGV[2])
redis.call('EXPIRE', key, 172800)
return day
"""
_BALANCE = """
local now = tonumber(redis.call('TIME')[1])
local day = math.floor((now + 28800) / 86400)
return redis.call('HGET', KEYS[1] .. ':' .. day, 'spent') or '0'
"""
_SETTLE = """
local prev = redis.call('HGET', KEYS[1], ARGV[1])
if not prev then return 0 end
redis.call('HINCRBY', KEYS[1], 'spent', tonumber(ARGV[2]) - tonumber(prev))
redis.call('HDEL', KEYS[1], ARGV[1])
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
    hold: tuple[str, str, Decimal, Decimal] | None = None

    @classmethod
    def begin(
        cls, auth: Any, router: Any, data: dict[str, Any], limits: AdmissionLimits, input_only: bool
    ) -> "ProjectBudget | None":
        key = getattr(auth, "metadata", None)
        if not isinstance(key, dict) or key.get("kind") != "internal" or not key.get("project_id"):
            return None
        project = str(key["project_id"])
        limit = next(
            (item.daily_micros for item in limits.projects if str(item.project) == project), None
        )
        if limit is None:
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
            limit,
            _prompt_bytes(data),
            0 if input_only else output * (data.get("n") or 1),
            quotes,
        )

    async def remaining(self) -> int | None:
        # 选路提示仅用于预算降档，真正的硬上限在 reserve 内原子校验。
        try:
            async with asyncio.timeout(0.05):
                spent = int(await _shared_client().eval(_BALANCE, 1, self.key))
            return max(0, (self.limit - spent) * 100 // self.limit)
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
                day = await _shared_client().eval(
                    _RESERVE, 1, self.key, item, str(amount), str(self.limit)
                )
        except Exception as exc:
            raise _reject(503, "project_budget_unavailable", "项目预算服务暂不可用") from exc
        if not day:
            raise _reject(
                402, "project_budget_exceeded", "项目日预算不足，请调整输出上限或申请调额"
            )
        self.hold = (self.key + ":" + str(day), item, incoming, outgoing)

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
        key, item, incoming, outgoing = self.hold
        amount = math.ceil(inputs * incoming + outputs * outgoing)
        try:
            async with asyncio.timeout(0.5):
                await _shared_client().eval(_SETTLE, 1, key, item, str(amount))
            self.hold = None
        except Exception:
            logger.warning("project usage unavailable; retaining reservation")
