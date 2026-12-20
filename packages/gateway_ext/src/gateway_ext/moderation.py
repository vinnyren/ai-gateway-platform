"""客户组织调用的内容安全（方案 5.12）：输入同步审核，流式输出按句缓冲送审后再下发。

- 只审客户组织令牌；部门调用不做实时审核（只留存）。
- 输入：pre-call 钩子里审核请求正文，命中即 400 content_policy_violation，不预扣、不计费。
- 输出（流式）：每个 choice 的 content 与 reasoning_content 各自一个句子缓冲；整句送审通过才
  下发，命中即把当前块改为空内容＋finish_reason=content_filter 并结束流（PoC 方式 A）。
  截断的调用 LiteLLM 不产生回调（PoC #9），由 on_truncate 回调自报结算事件与留存内容。
- 输出（非流式）：整段送审，命中即清空内容、finish_reason=content_filter；用量照常由 LiteLLM
  的成功回调结算。
- 审核服务故障：默认 fail-closed（输入 503 moderation_unavailable，输出截断但不记违规），
  `GATEWAY_MODERATION_FAIL_OPEN=true` 时放行并记日志。

命中写一条 ModerationEvent（不含正文），门户按 24 小时命中次数自动冻结客户组织。
"""

import copy
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from litellm.proxy._types import ProxyException

from gateway_ext import content_screening as screening
from gateway_ext import lens_guard
from gateway_ext.metrics import MODERATION, MODERATION_SECONDS
from gateway_ext.publisher import STREAM_MAXLEN, StreamPublisher, _shared_client
from gateway_ext.usage import token_principal
from gw_contracts.content_policy import ContentPolicy
from gw_contracts.events import CUSTOMER_ORG_FIELD
from gw_contracts.moderation import (
    MODERATION_STREAM,
    PASS,
    ContentModerator,
    KeywordModerator,
    ModerationEvent,
    ModerationResult,
    ModerationUnavailable,
    Stage,
)
from gw_domain.moderation import SentenceBuffer

logger = logging.getLogger("gateway_ext.moderation")

CONTENT_FILTER = "content_filter"
_TEXT_FIELDS = ("content", "reasoning_content")

OnTruncate = Callable[[dict[int, str], str], Awaitable[None]]
"""截断回调：已下发的文本（按 choice）与渠道 id。"""


def _flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in ("1", "true", "yes", "on")


class ModerationPublisher(StreamPublisher):
    def __init__(self, client: Any = None, min_replicas: int | None = None) -> None:
        super().__init__(MODERATION_STREAM, STREAM_MAXLEN, client, min_replicas)


def customer_key(user_api_key_dict: Any) -> dict[str, Any] | None:
    key_meta = getattr(user_api_key_dict, "metadata", None) or {}
    if key_meta.get("kind") != "customer" or not key_meta.get(CUSTOMER_ORG_FIELD):
        return None
    return dict(key_meta)


def request_text(data: dict[str, Any]) -> str:
    """请求里所有给模型看的文本：messages（含多模态的 text 片段）、prompt、input、system。"""
    parts: list[str] = []

    def collect(value: Any) -> None:
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict) and value.get("type") in (
            None,
            "text",
            "input_text",
            "function",
            "tool_result",
            "message",
            "function_call",
            "function_call_output",
        ):
            for field in (
                "content",
                "reasoning_content",
                "output",
                "text",
                "tool_calls",
                "function_call",
                "arguments",
                "function",
                "description",
            ):
                if field in value:
                    collect(value[field])

    for field in (
        "messages",
        "tools",
        "functions",
        "prompt",
        "input",
        "system",
        "query",
        "documents",
        "instruction",
        "instructions",
    ):
        if field in data:
            collect(data[field])
    return "\n".join(parts)


def _reject(code: int, kind: str, message: str) -> ProxyException:
    return ProxyException(message=message, type=kind, param=None, code=code)


def channel_of(chunk: Any) -> str:
    hidden = getattr(chunk, "_hidden_params", None) or {}
    return str(hidden.get("model_id") or "")


class ModerationGate:
    def __init__(
        self,
        moderator: ContentModerator | None = None,
        publisher: StreamPublisher | None = None,
        *,
        enabled: bool | None = None,
        fail_open: bool | None = None,
        max_chars: int | None = None,
        policy: ContentPolicy | None = None,
    ) -> None:
        self._policy = policy
        self._moderator = moderator
        self._guards = lens_guard.ModelGuards()
        self.publisher = publisher or ModerationPublisher()
        self.enabled = _flag("GATEWAY_MODERATION", True) if enabled is None else enabled
        self.fail_open = (
            _flag("GATEWAY_MODERATION_FAIL_OPEN", False) if fail_open is None else fail_open
        )
        self.max_chars = max_chars or int(os.environ.get("GATEWAY_MODERATION_MAX_CHARS", "200"))

    @property
    def moderator(self) -> ContentModerator:
        if self._moderator is None:
            self._moderator = KeywordModerator(_shared_client())
        return self._moderator

    async def _moderate(self, text: str, stage: Stage) -> ModerationResult:
        if not text.strip():
            return PASS
        started = time.perf_counter()
        try:
            result = await self.moderator.moderate(text, stage)
        except Exception as exc:
            MODERATION.labels(stage.value, "error").inc()
            logger.exception("moderation unavailable (%s)", stage)
            if self.fail_open:
                return PASS
            raise ModerationUnavailable(str(exc)) from exc
        finally:
            MODERATION_SECONDS.labels(stage.value).observe(time.perf_counter() - started)
        MODERATION.labels(stage.value, "blocked" if result.blocked else "pass").inc()
        return result

    async def _record(
        self, key: dict[str, Any], data: dict[str, Any], stage: Stage, result: ModerationResult
    ) -> None:
        await self.publisher.publish(
            ModerationEvent(
                event_id=uuid.uuid4().hex,
                call_id=str(data.get("litellm_call_id") or ""),
                customer_org_id=str(key[CUSTOMER_ORG_FIELD]),
                token_id=str(key.get("token_id") or ""),
                model=str(data.get("model") or ""),
                stage=stage,
                labels=result.labels,
                provider=result.provider,
                occurred_at=datetime.now(UTC),
            )
        )

    async def _screen_policy(self, key: dict[str, Any], data: dict[str, Any]) -> ContentPolicy:
        policy = await self._current()
        return policy.scoped(
            str(key[CUSTOMER_ORG_FIELD]),
            str(key.get("token_id") or ""),
            str(data.get("model") or ""),
        )

    async def _current(self) -> ContentPolicy:
        if self._policy is not None:
            return self._policy
        if (
            not os.getenv("GATEWAY_VALKEY_URL")
            and self._moderator is not None
            and not isinstance(self._moderator, KeywordModerator)
        ):
            return ContentPolicy()
        return await screening.snapshot(_shared_client())

    async def check_input(self, user_api_key_dict: Any, data: dict[str, Any]) -> None:
        meta = getattr(user_api_key_dict, "metadata", None)
        model = data.get("model")
        if (
            isinstance(model, str)
            and model
            and isinstance(meta, dict)
            and token_principal(meta)
            and os.getenv("GATEWAY_VALKEY_URL")
        ):
            rules = await self._guards.read(_shared_client(), model)
            if rules:
                lens_guard.enforce(rules, data, len(request_text(data)) if rules.input_chars else 0)
        key = customer_key(user_api_key_dict)
        if key is None or not self.enabled:
            return
        try:
            original = request_text(data)
            result = await self._moderate(original, Stage.INPUT)
            if not result.blocked and original.strip():
                policy = await self._screen_policy(key, data)
                extra = await screening.screen(policy, original, Stage.INPUT)
                if extra:
                    if extra.blocked:
                        result = extra
                    else:
                        await self._record(key, data, Stage.INPUT, extra)
                        if policy.inbound == "mask":
                            redacted = screening.replace_text(
                                data, policy, extra.provider == "guard:whole"
                            )
                            # 字段间换行可能组成完整指令。零散替换未消除命中时隐藏整段。
                            if policy.labels(request_text(redacted)):
                                redacted = screening.replace_text(data, policy, whole=True)
                            data.update(redacted)
        except ModerationUnavailable as exc:
            raise _reject(
                503, "moderation_unavailable", "内容安全服务暂不可用，请稍后重试"
            ) from exc
        if result.blocked:
            await self._record(key, data, Stage.INPUT, result)
            raise _reject(400, "content_policy_violation", "输入内容不符合内容安全规范")

    async def stream(
        self,
        user_api_key_dict: Any,
        response: AsyncIterator[Any],
        request_data: dict[str, Any],
        on_truncate: OnTruncate,
    ) -> AsyncIterator[Any]:
        key = customer_key(user_api_key_dict)
        if key is None or not self.enabled:
            async for chunk in response:
                yield chunk
            return
        try:
            policy = await self._screen_policy(key, request_data)
        except ModerationUnavailable as exc:
            raise _reject(503, "moderation_unavailable", "输出审核配置不可用") from exc
        buffers: dict[tuple[int, str], SentenceBuffer] = {}
        released: dict[int, str] = {}
        channel = ""
        last: Any = None

        async def review(ready: dict[tuple[int, str], str]) -> bool:
            """True：可以下发；False：已处理截断（记违规或审核故障），调用方结束流。"""
            for slot, text in ready.items():
                try:
                    result = await self._moderate(text, Stage.OUTPUT)
                    if not result.blocked:
                        extra = await screening.screen(policy, text, Stage.OUTPUT)
                        if extra:
                            await self._record(key, request_data, Stage.OUTPUT, extra)
                            if extra.blocked:
                                return False
                            if policy.outbound == "mask":
                                ready[slot] = screening.replace_text(
                                    text, policy, extra.provider == "guard:whole"
                                )
                except ModerationUnavailable:
                    return False
                if result.blocked:
                    await self._record(key, request_data, Stage.OUTPUT, result)
                    return False
            for (index, field), text in ready.items():
                if field == "content":
                    released[index] = released.get(index, "") + text
            return True

        async for chunk in response:
            last = chunk
            channel = channel or channel_of(chunk)
            ready: dict[tuple[int, str], str] = {}
            carried = False  # 块里有无需审核的东西（role、tool_calls、finish_reason、usage）
            for choice in getattr(chunk, "choices", None) or []:
                index = int(getattr(choice, "index", 0) or 0)
                delta = getattr(choice, "delta", None)
                finished = getattr(choice, "finish_reason", None) is not None
                for field in _TEXT_FIELDS:
                    text = getattr(delta, field, None) if delta is not None else None
                    buf = buffers.setdefault((index, field), SentenceBuffer(self.max_chars))
                    out = ""
                    if isinstance(text, str):
                        if policy.outbound == "off":
                            out = buf.feed(text)
                        else:
                            # 实体可跨句、跨块。启用增强检测时整段审完再输出，超过上限封闭截断。
                            buf.pending += text
                            if len(buf.pending) > 262144:
                                await on_truncate(released, channel)
                                yield _filtered(chunk)
                                return
                    if finished:
                        out += buf.flush()
                    if out:
                        ready[(index, field)] = out
                    if isinstance(text, str) and delta is not None:
                        setattr(delta, field, out or None)
                if finished or (
                    delta is not None
                    and (getattr(delta, "role", None) or getattr(delta, "tool_calls", None))
                ):
                    carried = True
            if getattr(chunk, "usage", None) is not None:
                carried = True
            if ready and not await review(ready):
                await on_truncate(released, channel)
                yield _filtered(chunk)
                return
            if ready and policy.outbound == "mask":
                for choice in chunk.choices:
                    index = int(getattr(choice, "index", 0) or 0)
                    for field in _TEXT_FIELDS:
                        if (index, field) in ready and getattr(choice, "delta", None) is not None:
                            setattr(choice.delta, field, ready[(index, field)])
            if ready or carried or not getattr(chunk, "choices", None):
                yield chunk
        # 上游没有发 finish_reason 就结束了：把缓冲里剩下的也审一遍
        rest = {k: buf.flush() for k, buf in buffers.items()}
        rest = {k: v for k, v in rest.items() if v}
        if rest and last is not None:
            last = copy.deepcopy(last)  # 原块已下发，尾巴另起一块
            if not await review(rest):
                await on_truncate(released, channel)
                yield _filtered(last)
                return
            for choice in getattr(last, "choices", None) or []:
                delta = getattr(choice, "delta", None)
                index = int(getattr(choice, "index", 0) or 0)
                for field in _TEXT_FIELDS:
                    if delta is not None:
                        setattr(delta, field, rest.get((index, field)))
            yield last

    async def check_output(
        self, user_api_key_dict: Any, data: dict[str, Any], response: Any
    ) -> None:
        """非流式响应：整段送审，命中即清空内容。"""
        key = customer_key(user_api_key_dict)
        if key is None or not self.enabled:
            return
        from gateway_ext.media_meter import units

        if units(data) and isinstance(text := getattr(response, "text", None), str):
            try:
                result = await self._moderate(text, Stage.OUTPUT)
                if not result.blocked:
                    policy = await self._screen_policy(key, data)
                    extra = await screening.screen(policy, text, Stage.OUTPUT)
                    if extra and extra.blocked:
                        result = extra
                    elif extra:
                        await self._record(key, data, Stage.OUTPUT, extra)
                        if policy.outbound == "mask":
                            response.text = screening.replace_text(
                                text, policy, extra.provider == "guard:whole"
                            )
            except ModerationUnavailable as exc:
                raise _reject(503, "moderation_unavailable", "转写结果审核暂不可用") from exc
            if result.blocked:
                await self._record(key, data, Stage.OUTPUT, result)
                raise _reject(400, "content_policy_violation", "转写输出未通过内容审核")
        for choice in getattr(response, "choices", None) or []:
            message = getattr(choice, "message", None)
            if message is None:
                continue
            text = "\n".join(
                value
                for field in _TEXT_FIELDS
                if isinstance(value := getattr(message, field, None), str)
            )
            try:
                result = await self._moderate(text, Stage.OUTPUT)
                if not result.blocked:
                    policy = await self._screen_policy(key, data)
                    extra = await screening.screen(policy, text, Stage.OUTPUT)
                    if extra:
                        if extra.blocked:
                            result = extra
                        else:
                            await self._record(key, data, Stage.OUTPUT, extra)
                            if policy.outbound == "mask":
                                for field in _TEXT_FIELDS:
                                    raw = getattr(message, field, None)
                                    if isinstance(raw, str):
                                        setattr(
                                            message,
                                            field,
                                            screening.replace_text(
                                                raw, policy, extra.provider == "guard:whole"
                                            ),
                                        )
            except ModerationUnavailable:
                result = ModerationResult(blocked=True)
            else:
                if result.blocked:
                    await self._record(key, data, Stage.OUTPUT, result)
            if result.blocked:
                for field in _TEXT_FIELDS:
                    if getattr(message, field, None) is not None:
                        setattr(message, field, "" if field == "content" else None)
                choice.finish_reason = CONTENT_FILTER


def _filtered(chunk: Any) -> Any:
    """把当前块改成截断信号：清空文本，finish_reason=content_filter。"""
    for choice in getattr(chunk, "choices", None) or []:
        delta = getattr(choice, "delta", None)
        if delta is not None:
            delta.content = ""
            if getattr(delta, "reasoning_content", None) is not None:
                delta.reasoning_content = None
            if getattr(delta, "tool_calls", None):
                delta.tool_calls = None
        choice.finish_reason = CONTENT_FILTER
    return chunk
