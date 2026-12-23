"""LiteLLM CustomLogger 钩子。

在 config.yaml 中以 `litellm_settings.callbacks: gateway_ext.hooks.proxy_handler_instance` 挂载。
已实现：
- 客户组织预扣（gateway_ext.billing）：额度不足、未开户、模型未上架、计费熔断时拒绝
- 入口请求与逐次部署尝试的独立终态事件（gateway_ext.trace）
- 结算事件（部门与客户组织令牌，经 Valkey Stream 发往 portal_worker）
- 内容留存：正文入队，worker 加密写入对象存储；部门可经审批关闭（gateway_ext.content）
- 内部实验模型硬过滤（gateway_ext.experiment，ADR-0018）：客户组织令牌请求 exp/ 模型一律拒绝
- 内容安全（gateway_ext.moderation）：客户组织输入同步审核；流式输出按句送审，截断时
  LiteLLM 不产生回调（PoC #9），由本钩子自报按已下发内容估算的结算事件与留存内容
- 来源 IP 白名单（gateway_ext.source_ip，方案 5.17）：令牌绑定的网段之外的调用方最先拒绝
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from contextvars import ContextVar, copy_context
from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter
from litellm.integrations.custom_logger import CustomLogger
from litellm.proxy._types import ProxyException

from gateway_ext import (
    admission,
    cache_flights,
    cost_routing,
    downstream,
    experiment,
    google_text,
    managed_pass,
    media_meter,
    project_budget,
    release_routing,
    routing,
    routing_capacity,
    routing_policy,
    source_ip,
)
from gateway_ext.attempts import AttemptWindow, retryable
from gateway_ext.billing import BILLING_FIELD, Reserver, _reject
from gateway_ext.content import MAX_BYTES, build_content_record, mark_retention
from gateway_ext.http_contract import RequestContext, current
from gateway_ext.key_grants import check_grant
from gateway_ext.moderation import CONTENT_FILTER, ModerationGate, channel_of
from gateway_ext.publisher import ContentPublisher, UsagePublisher
from gateway_ext.trace import Trace, TracePublisher, failure_code
from gateway_ext.usage import build_usage_event, token_principal
from gw_contracts import metrics
from gw_contracts.events import ContentRecord, UsageEvent, UsageSource, UsageTokens
from gw_contracts.inference import GOOGLE_TEXT, finish_google
from gw_contracts.request_trace import RequestTrace

logger = logging.getLogger("gateway_ext.hooks")

# LiteLLM 导入本模块即挂载回调：此时开启指标端口（GW_METRICS_PORT，未设置则不开）
metrics.serve()


class GatewayHooks(CustomLogger):
    def __init__(
        self,
        publisher: UsagePublisher | None = None,
        content_publisher: ContentPublisher | None = None,
        reserver: Reserver | None = None,
        moderation: ModerationGate | None = None,
        trace_publisher: Callable[[RequestTrace], None] | None = None,
    ) -> None:
        super().__init__()
        self.publisher = publisher or UsagePublisher()
        self.content_publisher = content_publisher or ContentPublisher()
        self.reserver = reserver or Reserver(refresh_s=1.0)
        self.moderation = moderation or ModerationGate()

        self.trace_publisher = trace_publisher
        self.messages_adapter: ContextVar[str | None] = ContextVar(
            "gateway_messages_adapter", default=None
        )
        self.trace: ContextVar[Trace | None] = ContextVar("gateway_trace", default=None)
        self.attempts: ContextVar[AttemptWindow | None] = ContextVar(
            "gateway_attempts", default=None
        )
        self.cost: ContextVar[cost_routing.CostFilter | None] = ContextVar(
            "gateway_cost", default=None
        )
        self.project: ContextVar[project_budget.ProjectBudget | None] = ContextVar(
            "gateway_project", default=None
        )
        self.proxy: Any = None
        self.customer_signer: asyncio.Task[None] | None = None
        self.policy_task: asyncio.Task[None] | None = None

    async def async_setup_proxy(self) -> APIRouter:
        # 仅完整代理镜像安装了原生端点的依赖。这里复用其鉴权、分发、回调和异常处理。
        from litellm.proxy import proxy_server
        from litellm.proxy.hooks.model_capacity_native import NativeDynamicRateLimiter
        from litellm.proxy.rerank_endpoints.endpoints import rerank

        self.proxy = proxy_server
        if downstream.webhook_config():
            self.customer_signer = asyncio.create_task(downstream.announce_signer())
        if self.policy_task is None:
            self.policy_task = asyncio.create_task(routing_policy.watch(proxy_server))
        routes = routing.rank_aliases(rerank)
        routes.include_router(
            routing_policy.endpoints(proxy_server, dynamic_type=NativeDynamicRateLimiter)
        )
        return routes

    async def async_on_customer_budget_event(self, event: Any) -> None:
        await downstream.budget_event(event)

    async def async_close_proxy(self) -> None:
        if self.customer_signer:
            self.customer_signer.cancel()
            await asyncio.gather(self.customer_signer, return_exceptions=True)
        if self.policy_task is not None:
            self.policy_task.cancel()
            await asyncio.gather(self.policy_task, return_exceptions=True)
            self.policy_task = None
        if isinstance(self.trace_publisher, TracePublisher):
            await self.trace_publisher.drain()

    async def _emit(self, kwargs: dict[str, Any], response: Any = None) -> None:
        payload = kwargs.get("standard_logging_object")
        ctx = current.get()
        if (ctx and ctx.pass_name) or (
            isinstance(payload, dict) and payload.get("call_type") == managed_pass.CALL_TYPE
        ):
            return  # 认证透传只在 ASGI 请求终态结算。
        # 图像回调可能只保留脱敏占位符，且与响应钩子的执行顺序不固定。
        # 最终成功的图像只在审核后的响应钩子发布，日志回调仍负责内容策略。
        image_success = (
            ctx
            and ctx.media_unit == "image"
            and (
                response is not None
                or (isinstance(payload, dict) and payload.get("status") == "success")
            )
        )
        if not image_success:
            event = build_usage_event(kwargs, response)
            if event is not None:
                await self.publisher.publish(event)
            else:
                await self.reserver.release_unused(kwargs)
        record = build_content_record(kwargs)
        if record is not None:
            await self.content_publisher.publish(record)

    async def async_pre_call_hook(
        self,
        user_api_key_dict: Any,
        cache: Any,
        data: dict[str, Any],
        call_type: str,
    ) -> dict[str, Any]:
        original = data
        context = current.get()
        passthrough = context if context and context.pass_name else None
        if passthrough:
            data = managed_pass.billing_input(passthrough, original)
        trace = (
            Trace.begin(self.trace_publisher, user_api_key_dict, data)
            if self.trace_publisher
            else None
        )
        self.trace.set(trace)
        self.messages_adapter.set(None)
        self.attempts.set(None)
        self.cost.set(None)
        self.project.set(None)
        release_routing.assign(user_api_key_dict)
        stage = "source_ip"
        try:
            limits = admission.config(self.proxy)
            await source_ip.authorize(user_api_key_dict, data, call_type, limits)
            stage = "key_grant"
            check_grant(user_api_key_dict, data)
            if (
                context
                and context.google_model
                and (call_type not in GOOGLE_TEXT or context.google_model != data.get("model"))
            ):
                raise _reject(
                    400, "invalid_request_error", "请使用路径中的模型和非流式 Google 文本入口"
                )
            if passthrough or call_type == managed_pass.CALL_TYPE:
                managed_pass.authorize(user_api_key_dict, original, passthrough, call_type)
            stage = "customer"
            downstream.check_customer(user_api_key_dict)
            stage = "experiment"
            experiment.check(user_api_key_dict, data)
            stage = "routing"
            router = self.proxy.llm_router if self.proxy else None
            self.attempts.set(AttemptWindow.begin(router, data, limits))
            routing_policy.enforce(user_api_key_dict, data, call_type)
            input_only = routing.check_request(router, data, call_type, limits.default_output)
            if passthrough:
                media_meter.stamp(data, 1)
                input_only = True
            self.cost.set(
                cost_routing.CostFilter.begin(
                    router,
                    data,
                    0 if input_only else self.reserver.default_max_output_tokens,
                    user_api_key_dict,
                )
            )
            if ctx := current.get():
                ctx.stream = data.get("stream") is True
                ctx.alias = str(data.get("model") or "")
                if call_type in media_meter.MODES:
                    ctx.media_unit = (
                        "image" if media_meter.MODES[call_type] == "image_generation" else "second"
                    )
                await ctx.check(user_api_key_dict, limits)
            if limits.projects or limits.ceilings or limits.require_project:
                self.project.set(
                    project_budget.ProjectBudget.begin(
                        user_api_key_dict, router, data, limits, input_only
                    )
                )
            if (
                (cost := self.cost.get())
                and (project := self.project.get())
                and any(rule.remaining_below for rule in cost.plan.rules)
            ):
                cost.remaining = await project.remaining()
            if passthrough and self.project.get():
                raise _reject(503, "project_cost_unknown", "透传无法核验项目渠道成本")
            if limits.scopes:
                # TPM 按估算输入与请求的输出上限计数，重试不重复消费入口额度。
                tokens = 0
                if any(r.tpm for r in limits.scopes):
                    from gateway_ext.moderation import request_text

                    tokens = routing.count_tokens(
                        str(data.get("model") or ""), text=request_text(data)
                    )
                    if not input_only:
                        tokens += self.reserver._max_output(data)
                await admission.acquire(
                    limits, user_api_key_dict, data, media_meter.units(data) or tokens
                )
            await routing_capacity.acquire(self.proxy)
            mark_retention(user_api_key_dict, data)
            stage = "input"
            pass_input = data.get("input") if passthrough else None
            await self.moderation.check_input(user_api_key_dict, data)
            if passthrough and pass_input != data.get("input"):
                raise _reject(400, "content_policy_violation", "透传正文需要脱敏，请处理后重新提交")
            if context:
                await cache_flights.join(context, data)
            stage = "billing"
            await self.reserver.reserve(user_api_key_dict, data, input_only=input_only)
            if (
                (ctx := current.get())
                and not any(
                    data.get(k) for k in ("tools", "functions", "response_format", "output_config")
                )
                and (data.get("n") or 1) == 1
            ):
                ctx.fallback_text = limits.fallback_text.strip()
        except (Exception, asyncio.CancelledError) as exc:
            if isinstance(exc, ProxyException) and (ctx := current.get()):
                ctx.local_error = (exc.type, exc.message)
                ctx.local_status = int(exc.code)
            await routing_capacity.release()
            if trace:
                trace.finish(stage, failure_code(exc))
            raise
        metadata = data.get("metadata")
        stash = metadata.get(BILLING_FIELD) if isinstance(metadata, dict) else None
        if context and context.cache_flight and isinstance(stash, dict):
            cache_flights.stamp_input(data, stash)
        if trace and isinstance(stash, dict) and stash.get("hold_id"):
            trace.identity["hold_id"] = str(stash["hold_id"])
        if context and call_type in ("rerank", "arerank"):
            # LiteLLM 的重排端点可能只回调部署层。由 HTTP 终态收尾，
            # 沿用预检任务的租约上下文，已发出的请求终态不再发布。
            owner = copy_context()

            async def finish_rank(success: bool) -> None:
                if trace and trace.finished:
                    return
                if trace:
                    trace.finish(
                        "complete" if success else "upstream", "" if success else "rank_failed"
                    )
                await asyncio.shield(asyncio.create_task(routing_capacity.release(), context=owner))

            context.rank_finalize = finish_rank
        if call_type in GOOGLE_TEXT:
            finish_google(data)
        if passthrough:
            managed_pass.bind(
                passthrough, user_api_key_dict, data, trace, self.publisher, self.reserver
            )
        return original

    async def async_filter_deployments(
        self,
        model: str,
        healthy_deployments: list[dict[str, Any]],
        messages: Any,
        request_kwargs: dict[str, object] | None = None,
        parent_otel_span: Any = None,
    ) -> list[dict[str, Any]]:
        cost = self.cost.get()
        attempts = self.attempts.get()
        if attempts:
            healthy_deployments = await attempts.narrow(healthy_deployments)
            if not cost and attempts.channels:
                unused = [
                    d
                    for d in healthy_deployments
                    if (d.get("model_info") or {}).get("id") not in attempts.channels
                ]
                healthy_deployments = unused or healthy_deployments
        if (
            not cost
            or not healthy_deployments
            or not any(
                (entry.get("model_info") or {}).get("gw_model_kind")
                for entry in healthy_deployments
            )
        ):
            return healthy_deployments
        managed = [
            d for d in healthy_deployments if (d.get("model_info") or {}).get("gw_model_kind")
        ]
        await cost.refresh(managed)
        decision = cost.choose(model, managed, attempts.channels if attempts else set())
        if ctx := current.get():
            # 只标记本次候选集。允许 Router 尝试已授权的其他模型。
            ctx.cost_blocked = not decision.chosen and bool(decision.candidates)
        if trace := self.trace.get():
            await cost_routing.record(trace.identity["request_id"], decision)
            project = self.project.get()
            if project and decision.chosen and cost.remaining is not None:
                project.pending_transition = (
                    model,
                    decision.chosen,
                    trace.identity["request_id"],
                    cost.remaining,
                    cost.budget_rule,
                )
        return [d for d in managed if d["model_info"]["id"] == decision.chosen]

    async def async_pre_call_deployment_hook(self, kwargs: dict[str, Any], call_type: Any) -> None:
        # The Messages adapter invokes acompletion on the same deployment. Its nested
        # callback is not a second upstream attempt. Consume this marker exactly once.
        prior = self.messages_adapter.get()
        kind = getattr(call_type, "value", call_type)
        info = kwargs.get("model_info")
        channel = info.get("id") if isinstance(info, dict) else None
        self.messages_adapter.set(None)
        if prior and prior == channel and kind == "acompletion":
            return
        if attempts := self.attempts.get():
            attempts.before(kwargs)
            if attempts.circuit and attempts.active:
                await attempts.circuit.start(attempts.active)
        if project := self.project.get():
            try:
                await project.reserve(kwargs)
            except ProxyException as exc:
                if ctx := current.get():
                    ctx.local_error = (exc.type, exc.message)
                    ctx.local_status = int(exc.code)
                if attempts := self.attempts.get():
                    attempts.terminal = exc
                    if attempts.circuit:
                        await attempts.circuit.finish(None)
                raise
        release_routing.select_version(kwargs, self.proxy.llm_router if self.proxy else None)
        if cost := self.cost.get():
            cost.start(kwargs)
        if trace := self.trace.get():
            trace.deploy(kwargs)
        if channel and kind in ("anthropic_messages", "aanthropic_messages"):
            self.messages_adapter.set(channel)

    async def async_post_call_failure_deployment_hook(
        self,
        request_data: Mapping[str, object],
        exception: Exception,
        call_type: Any,
        fallback_depth: int | None = None,
    ) -> None:
        self.messages_adapter.set(None)
        if attempts := self.attempts.get():
            attempts.failed(exception)
            if attempts.circuit:
                await attempts.circuit.finish(True if retryable(exception) else None)
        if cost := self.cost.get():
            await cost.finish(exception)
        if trace := self.trace.get():
            trace.end_attempt(failure_code(exception))

    async def async_post_call_success_deployment_hook(
        self, request_data: dict[str, Any], response: Any, call_type: Any
    ) -> None:
        self.messages_adapter.set(None)
        if (attempts := self.attempts.get()) and attempts.circuit:
            await attempts.circuit.finish(False)
        if cost := self.cost.get():
            await cost.finish()
        if project := self.project.get():
            await project.settle(response)
        if trace := self.trace.get():
            trace.end_attempt()

    async def async_post_call_failure_hook(
        self,
        request_data: dict[str, Any],
        original_exception: Exception,
        user_api_key_dict: Any,
        traceback_str: str | None = None,
    ) -> None:
        await routing_capacity.release()
        if trace := self.trace.get():
            trace.finish("upstream" if trace.last else "routing", failure_code(original_exception))
        elif self.trace_publisher and request_data.get("model"):
            trace = Trace.begin(self.trace_publisher, user_api_key_dict, request_data)
            if trace:
                self.trace.set(trace)
                trace.finish("admission", failure_code(original_exception))

    async def async_post_call_streaming_iterator_hook(
        self, user_api_key_dict: Any, response: Any, request_data: dict[str, Any]
    ) -> Any:
        trace = self.trace.get()
        if trace:
            trace.check_cache(request_data, response)

        attempts = self.attempts.get()

        async def upstream() -> Any:
            async for chunk in response:
                if attempts and not attempts.released:
                    attempts.received()
                if project := self.project.get():
                    await project.settle(chunk)
                if trace:
                    trace.upstream_chunk()
                yield chunk
            if attempts and attempts.circuit:
                await attempts.circuit.finish(False)
            if trace:
                trace.end_attempt()

        truncated = partial(self._truncated, user_api_key_dict, request_data)
        released: list[str] = []
        channel = ""
        interrupted = ""
        filtered = False
        try:
            async for chunk in self.moderation.stream(
                user_api_key_dict, upstream(), request_data, truncated
            ):
                channel = channel or channel_of(chunk)
                filtered |= _filtered(chunk)
                if not filtered:
                    released.extend(_fragments(chunk))
                if trace:
                    trace.released_chunk()
                    if _filtered(chunk):
                        trace.finish("output", CONTENT_FILTER)
                yield chunk
        except (Exception, asyncio.CancelledError, GeneratorExit) as exc:
            ctx = current.get()
            timed_out = bool(ctx and ctx.deadline and ctx.deadline.expired())
            interrupted = "timeout" if timed_out else failure_code(exc)
            if ctx:
                ctx.interrupted = True
            if attempts and attempts.circuit:
                await attempts.circuit.finish(True if timed_out or retryable(exc) else None)
            if trace:
                trace.finish("stream", interrupted)
            raise
        finally:
            # 断连或审核截断都要立刻关闭真实上游迭代器，不能等垃圾回收。
            try:
                if close := getattr(response, "aclose", None):
                    async with asyncio.timeout(1):
                        await close()
            except Exception:
                logger.warning("stream close failed")
            finally:
                if attempts and attempts.circuit:
                    await attempts.circuit.finish(None)
                await routing_capacity.release()
                if released and interrupted and not filtered:
                    await truncated(
                        {0: "".join(released)},
                        channel or (attempts.active if attempts else ""),
                        reason=interrupted,
                    )
        if trace:
            trace.finish("complete")

    async def async_post_call_response_headers_hook(
        self,
        data: dict[str, Any],
        user_api_key_dict: Any,
        response: Any,
        request_headers: dict[str, str] | None = None,
        litellm_call_info: dict[str, Any] | None = None,
    ) -> dict[str, str] | None:
        # LiteLLM 转写入口只调用响应头钩子。若审核失败，ASGI 合约会拒绝未确认的正文。
        if (ctx := current.get()) and ctx.media_unit == "second" and ctx.media_quantity is None:
            await self.async_post_call_success_hook(data, user_api_key_dict, response)
        return None

    async def _settle_images(
        self,
        ctx: RequestContext,
        data: dict[str, Any],
        auth: Any,
        response: Any,
    ) -> None:
        if (
            ctx.media_quantity is not None
            or token_principal(getattr(auth, "metadata", None) or {}) is None
        ):
            return
        trace = self.trace.get()
        channel = channel_of(response) or (trace.last.channel if trace and trace.last else "")
        end = datetime.now(UTC).timestamp()
        call = data.get("litellm_call_id") or ctx.request_id
        fields = {
            "litellm_call_id": call,
            "litellm_params": {"metadata": data.get("metadata") or {}},
            "standard_logging_object": {
                "id": call,
                "status": "success",
                "call_type": "image_generation",
                "model_group": ctx.alias,
                "model_id": channel,
                "startTime": end - (asyncio.get_running_loop().time() - ctx.started),
                "endTime": end,
                "metadata": {"user_api_key_auth_metadata": auth.metadata},
            },
        }
        event = build_usage_event(fields, response)
        if event is None or not await self.publisher.publish(event):
            raise _reject(503, "metering_unavailable", "无法确认图像用量，请核查调用记录")

    async def async_post_call_success_hook(
        self, data: dict[str, Any], user_api_key_dict: Any, response: Any
    ) -> Any:
        await routing_capacity.release()
        ctx = current.get()
        quantity = media_meter.units(data)
        if ctx and ctx.media_unit == "image" and quantity:
            quantity = media_meter.image_count(response, quantity)
        if project := self.project.get():
            await project.settle(
                SimpleNamespace(usage={"prompt_tokens": quantity, "completion_tokens": 0})
                if quantity
                else response
            )
        trace = self.trace.get()
        if ctx:
            ctx.cached = Trace.cached(data, response)
        if trace:
            trace.check_cache(data, response)
        try:
            if ctx and ctx.google_model:
                await google_text.verify(
                    self.moderation, user_api_key_dict, data, response, self.project.get()
                )
                ctx.google_verified = True
            else:
                await self.moderation.check_output(user_api_key_dict, data, response)
            if ctx and ctx.media_unit and quantity:
                if ctx.media_unit == "image":
                    await self._settle_images(ctx, data, user_api_key_dict, response)
                ctx.media_quantity = quantity
        except (Exception, asyncio.CancelledError) as exc:
            if ctx and ctx.google_model and isinstance(exc, ProxyException):
                ctx.local_error = (exc.type, exc.message)
                ctx.local_status = int(exc.code)
            if trace:
                trace.finish("output", failure_code(exc))
            raise
        if trace:
            if _filtered(response):
                trace.finish("output", CONTENT_FILTER)
            else:
                trace.finish("complete")
        return response

    async def _truncated(
        self,
        user_api_key_dict: Any,
        request_data: dict[str, Any],
        released: dict[int, str],
        channel: str,
        *,
        reason: str = CONTENT_FILTER,
    ) -> None:
        """流中断或被内容安全截断：自报结算事件（usage 按已下发内容估算）与留存内容。

        若上游恰好在同一块结束、LiteLLM 也发了成功回调，两条结算事件带同一预扣 id，
        worker 按预扣 id 幂等结算，只记一次。
        """
        key_meta = getattr(user_api_key_dict, "metadata", None) or {}
        principal = token_principal(key_meta)
        if principal is None:
            return
        kind, principal_id = principal
        model = str(request_data.get("model") or "")
        call_id = str(request_data.get("litellm_call_id") or "")
        metadata = request_data.get("metadata") or {}
        stash = metadata.get(BILLING_FIELD) if isinstance(metadata, dict) else None
        stash = stash if isinstance(stash, dict) else {}
        output = "".join(released.values())
        now = datetime.now(UTC)
        try:
            usage = UsageTokens(
                input_tokens=routing.count_tokens(
                    model, messages=request_data.get("messages") or []
                ),
                output_tokens=routing.count_tokens(model, text=output),
            )
            version = stash.get("price_version")
            await self.publisher.publish(
                UsageEvent(
                    call_id=call_id or str(stash.get("hold_id") or ""),
                    principal_kind=kind,
                    principal_id=principal_id,
                    token_id=str(key_meta["token_id"]),
                    project_id=key_meta.get("project_id"),
                    employee_id=key_meta.get("employee_id"),
                    model=model,
                    channel_id=channel,
                    usage=usage,
                    succeeded=False,
                    occurred_at=now,
                    usage_source=UsageSource.ESTIMATED,
                    hold_id=str(stash["hold_id"]) if stash.get("hold_id") else None,
                    price_version=version if isinstance(version, int) else None,
                    reservation=stash.get("reservation") if stash.get("hold_id") else None,
                )
            )
            if reason != CONTENT_FILTER:
                # 仅补报计量，不因客户端断开额外留存内容或工具参数。
                return
            record = ContentRecord(
                call_id=call_id or "truncated",
                principal_kind=kind,
                principal_id=principal_id,
                token_id=str(key_meta["token_id"]),
                project_id=key_meta.get("project_id"),
                employee_id=key_meta.get("employee_id"),
                model=model,
                succeeded=False,
                occurred_at=now,
                request=request_data.get("messages"),
                response={
                    "choices": [
                        {"index": i, "message": {"content": text}, "finish_reason": CONTENT_FILTER}
                        for i, text in sorted(released.items())
                    ]
                },
                error=CONTENT_FILTER,
            )
            size = len(record.model_dump_json())
            if size > MAX_BYTES:
                record = record.model_copy(
                    update={"request": None, "response": None, "oversize_bytes": size}
                )
            await self.content_publisher.publish(record)
        except Exception:
            # 不能影响已经下发的截断信号；预扣到期后 worker 兜底释放（方案 5.5）
            logger.exception("failed to report truncated call %s", call_id)

    async def async_log_success_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        await self._emit(kwargs, response_obj)

    async def async_log_failure_event(
        self, kwargs: dict[str, Any], response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        # 有 usage 即计费（失败、断连的调用也可能有 usage，PoC #3）；请求正文已发出，同样留存
        await self._emit(kwargs)


def _fragments(chunk: Any) -> list[str]:
    """取审核后实际输出的增量，避免对每个小块单独分词。"""

    def get(obj: Any, name: str) -> Any:
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)

    pieces: list[Any] = []
    for choice in get(chunk, "choices") or ():
        delta = get(choice, "delta")
        pieces.extend((get(delta, "content"), get(delta, "reasoning_content")))
        for tool in get(delta, "tool_calls") or ():
            pieces.append(get(get(tool, "function"), "arguments"))
    if get(chunk, "type") == "content_block_delta":
        delta = get(chunk, "delta")
        pieces.extend((get(delta, "text"), get(delta, "partial_json"), get(delta, "thinking")))
    if get(chunk, "type") in (
        "response.output_text.delta",
        "response.function_call_arguments.delta",
    ):
        pieces.append(get(chunk, "delta"))
    return [piece for piece in pieces if isinstance(piece, str) and piece]


def _filtered(response: Any) -> bool:
    return any(
        getattr(choice, "finish_reason", None) == CONTENT_FILTER
        for choice in getattr(response, "choices", None) or ()
    )


proxy_handler_instance = GatewayHooks(
    trace_publisher=TracePublisher(), reserver=Reserver(require_publication=True, refresh_s=1.0)
)
