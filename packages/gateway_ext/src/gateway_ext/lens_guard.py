"""对门户签发的客户及内部令牌执行已复核的模型护栏，在预扣前拒绝。"""

import asyncio
import logging
from typing import Any, Never

from litellm.proxy._types import ProxyException
from prometheus_client import Counter
from redis.exceptions import RedisError

from gw_contracts.lens_guard import GUARDS, LensGuard, LensRules

logger = logging.getLogger(__name__)
_DECISIONS = Counter("gw_lens_guard_total", "智能观测护栏处置", ["result"])


for _reason in ("paused", "input_limit", "output_limit", "unavailable"):
    _DECISIONS.labels(_reason)


class ModelGuards:
    def __init__(self) -> None:
        self._known: dict[str, LensGuard] = {}

    async def read(self, client: Any, model: str) -> LensRules | None:
        try:
            async with asyncio.timeout(0.25):
                raw = await client.hget(GUARDS, model)
            previous = self._known.get(model)
            if raw is None and previous is None:
                return None
            guard = LensGuard.model_validate_json(raw or b"")
            if guard.model != model or (
                previous
                and (
                    previous.version > guard.version
                    or (previous.version == guard.version and previous != guard)
                )
            ):
                raise ValueError
            self._known[model] = guard
            return guard.rules
        except (RedisError, TimeoutError, ValueError):
            # 无法证实当前版本，旧规则可能比已批准的版本宽松，冷启动和热更新一致拒绝。
            logger.warning("Lens guard verification unavailable")
            _reject("unavailable", "无法核验模型护栏，请稍后重试", 503)


def _reject(reason: str, message: str, code: int = 400) -> Never:
    _DECISIONS.labels(reason).inc()
    raise ProxyException(message=message, type="lens_guard_" + reason, param=None, code=code)


def enforce(rules: LensRules, data: dict[str, Any], chars: int) -> None:
    if rules.paused:
        _reject("paused", "该模型已暂停接入，请联系管理员", 503)
    if rules.input_chars is not None and chars > rules.input_chars:
        _reject("input_limit", f"文本输入不得超过 {rules.input_chars} 个字符")
    if rules.output_tokens is not None:
        bounds = [
            data[k]
            for k in ("max_tokens", "max_output_tokens", "max_completion_tokens")
            if data.get(k) is not None
        ]
        count = data.get("n", 1)
        if (
            type(count) is not int
            or count < 1
            or not bounds
            or any(type(n) is not int or n < 1 or n * count > rules.output_tokens for n in bounds)
        ):
            _reject("output_limit", f"请指定输出上限，各候选合计不超过 {rules.output_tokens} Token")
