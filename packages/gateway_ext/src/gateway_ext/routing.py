"""LiteLLM 1.113.3 的路由适配器。只读当前进程已加载的部署，不在热路径回查门户。"""

import json
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.routing import APIRoute

from gateway_ext.billing import _reject
from gw_domain.catalog import ModelKind
from gw_domain.moderation import estimate_tokens


class RankAlias(APIRoute):
    """在执行原生鉴权依赖前规范化别名，让两条路径接受相同的模型、预算和权限检查。"""

    def get_route_handler(self) -> Any:
        handler = super().get_route_handler()

        async def canonical(request: Request) -> Any:
            path = request.scope["path"].removesuffix("/rank") + "/rerank"
            request.scope.update(path=path, raw_path=path.encode())
            return await handler(request)

        return canonical


def rank_aliases(endpoint: Callable[..., Any]) -> APIRouter:
    router = APIRouter(route_class=RankAlias)
    for path in ("/rank", "/v1/rank"):
        router.add_api_route(path, endpoint, methods=["POST"], tags=["rerank"])
    return router


def count_tokens(model: str, *, messages: Any = None, text: str | None = None) -> int:
    """LiteLLM 本地分词，未知模型或分词失败时按字符估算。"""
    try:
        import litellm

        if messages is not None:
            return int(litellm.token_counter(model=model, messages=messages))
        return int(litellm.token_counter(model=model, text=text or ""))
    except Exception:
        raw = text if messages is None else json.dumps(messages, ensure_ascii=False, default=str)
        return estimate_tokens(raw or "")


def _positive_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_documents(data: dict[str, Any], limit: int | None) -> None:
    docs = data.get("documents")
    if not _positive_text(data.get("query")) or not isinstance(docs, list) or not docs:
        raise _reject(400, "invalid_request_error", "重排需要 query 和非空 documents 数组")
    if limit is not None and len(docs) > limit:
        raise _reject(400, "invalid_request_error", f"单次重排最多提交 {limit} 篇文档")
    if not all(_positive_text(d) for d in docs):
        raise _reject(400, "invalid_request_error", "documents 只接受非空文本")
    top = data.get("top_n")
    if top is not None and (type(top) is not int or not 1 <= top <= len(docs)):
        raise _reject(400, "invalid_request_error", "top_n 应在 1 和文档数之间")


def _check_embeddings(data: dict[str, Any], dimensions: int | None) -> None:
    raw = data.get("input")
    if not (
        _positive_text(raw) or (isinstance(raw, list) and raw and all(map(_positive_text, raw)))
    ):
        raise _reject(400, "invalid_request_error", "向量 input 只接受非空文本或文本数组")
    requested = data.get("dimensions")
    if requested is not None and (type(requested) is not int or requested <= 0):
        raise _reject(400, "invalid_request_error", "向量维度必须为正整数")
    if dimensions is not None:
        if requested is not None and requested != dimensions:
            raise _reject(400, "invalid_request_error", f"该模型固定输出 {dimensions} 维向量")
        data["dimensions"] = dimensions


_OUTPUT_FIELDS = {"max_tokens", "max_completion_tokens", "max_output_tokens"}


def _check_chat(data: dict[str, Any], call_type: str) -> None:
    extra = data.get("extra_body")
    if isinstance(extra, dict) and extra.keys() & (
        _OUTPUT_FIELDS
        | {
            "messages",
            "input",
            "prompt",
            "instructions",
            "system",
            "tools",
            "functions",
            "model",
            "stream",
            "n",
            "temperature",
            "top_p",
            "stop",
            "tool_choice",
            "response_format",
            "timeout",
            "max_retries",
        }
    ):
        raise _reject(400, "invalid_request_error", "受管参数必须使用顶层字段")
    if data.get("stream") is not None and type(data["stream"]) is not bool:
        raise _reject(400, "invalid_request_error", "stream 必须为布尔值")
    if data.get("stream") is None:
        data["stream"] = False
    if call_type in ("responses", "aresponses"):
        if not data.get("input") and not data.get("previous_response_id"):
            raise _reject(400, "invalid_request_error", "请提供 input 或上一轮响应 ID")
    elif call_type in ("text_completion", "atext_completion"):
        if not data.get("prompt"):
            raise _reject(400, "invalid_request_error", "请提供非空 prompt")
    else:
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages:
            raise _reject(400, "invalid_request_error", "请提供非空 messages 数组")
        for msg in messages:
            if not isinstance(msg, dict) or msg.get("role") not in (
                "user",
                "assistant",
                "system",
                "developer",
                "tool",
                "function",
            ):
                raise _reject(400, "invalid_request_error", "请检查消息和角色")
            body = msg.get("content")
            if not (
                isinstance(body, str)
                or (isinstance(body, list) and body and all(isinstance(v, dict) for v in body))
                or (
                    msg["role"] == "assistant"
                    and (msg.get("tool_calls") or msg.get("function_call"))
                )
            ):
                raise _reject(400, "invalid_request_error", "消息应包含文本、内容块或工具调用")
    bounds = [data[k] for k in _OUTPUT_FIELDS if data.get(k) is not None]
    if len(bounds) > 1 or any(type(v) is not int or not 1 <= v <= 2**31 - 1 for v in bounds):
        raise _reject(400, "invalid_request_error", "输出上限只允许指定一个正整数")
    count = data.get("n")
    if count is not None and (type(count) is not int or not 1 <= count <= 128):
        raise _reject(400, "invalid_request_error", "n 应为 1 到 128 之间的整数")
    for name, high in (("temperature", 2), ("top_p", 1)):
        value = data.get(name)
        if value is not None and (type(value) not in (int, float) or not 0 <= value <= high):
            raise _reject(400, "invalid_request_error", f"{name} 应为 0 到 {high} 之间的数值")
    stop = data.get("stop")
    if stop is not None and not (
        _positive_text(stop) or (isinstance(stop, list) and stop and all(map(_positive_text, stop)))
    ):
        raise _reject(400, "invalid_request_error", "stop 应为非空文本或文本数组")


def _check_context(model: str, data: dict[str, Any], limit: int, mode: str) -> None:
    # 向量按每条文本，重排按每对查询与文档，对话计入显式输出上限。
    if mode == "embedding":
        raw = data["input"]
        total = max(count_tokens(model, text=t) for t in (raw if isinstance(raw, list) else [raw]))
    elif mode == "rerank":
        total = count_tokens(model, text=data["query"]) + max(
            count_tokens(model, text=d) for d in data["documents"]
        )
    else:
        total = count_tokens(model, messages=data["messages"]) if data.get("messages") else 0
        for field in (
            "input",
            "prompt",
            "system",
            "tools",
            "functions",
            "instructions",
            "response_format",
        ):
            if field in data:
                total += count_tokens(
                    model, text=json.dumps(data[field], ensure_ascii=False, default=str)
                )
        total += max(
            (
                value
                for field in ("max_tokens", "max_completion_tokens", "max_output_tokens")
                if type(value := data.get(field)) is int and value > 0
            ),
            default=0,
        )
    if total > limit:
        raise _reject(400, "context_length_exceeded", f"预计上下文超过 {limit} token")


def check_request(router: Any, data: dict[str, Any], call_type: str) -> bool:
    """返回是否只预扣输入。类型来自代理分发，限制来自门户投影，不信任请求中的 model_info。"""
    model = str(data.get("model") or "")
    if call_type in ("embedding", "aembedding"):
        mode = "embedding"
    elif call_type in ("rerank", "arerank"):
        mode = "rerank"
    else:
        mode = "chat"
    entries = router.registry().deployments(model_name=model) if router and model else ()
    if router and model and not entries:
        # 原生虚拟组的成员也要经过门户的类型、维度、上下文及请求覆盖检查。
        entries = router.registry().deployments(model_name=model, source="routing_groups")
    infos = [e.get("model_info") or {} for e in entries or ()]
    managed = [info for info in infos if info.get("gw_model_kind")]
    if managed:
        if mode == "chat" and call_type not in {
            "completion",
            "acompletion",
            "text_completion",
            "atext_completion",
            "responses",
            "aresponses",
            "anthropic_messages",
            "aanthropic_messages",
            "messages",
        }:
            raise _reject(400, "model_endpoint_mismatch", "请通过对话接口调用该模型")
        kinds = {info["gw_model_kind"] for info in managed}
        if len(kinds) != 1 or len(infos) != len(managed):
            raise _reject(503, "model_unavailable", "模型渠道配置正在同步，请稍后重试")
        if ModelKind(next(iter(kinds))).mode != mode:
            raise _reject(400, "model_endpoint_mismatch", "请求接口与渠道的模型类型不符")
        if any(
            data.get(k)
            for k in (
                "fallbacks",
                "api_base",
                "api_key",
                "custom_llm_provider",
                "specific_deployment",
            )
        ):
            raise _reject(400, "invalid_request_error", "不允许覆盖平台配置的渠道")
        # 控制参数来自部署配置，不接受请求体覆盖。
        for key in ("timeout", "request_timeout", "max_retries", "num_retries", "model_info"):
            data.pop(key, None)

    def minimum(name: str) -> int | None:
        return min((i[name] for i in managed if i.get(name) is not None), default=None)

    if mode == "chat" and managed:
        _check_chat(data, call_type)
    if mode != "chat":
        # 不能通过提供商的额外参数覆盖已经检查过的正文、维度或模型。
        extra = data.get("extra_body")
        if isinstance(extra, dict) and extra.keys() & {
            "model",
            "input",
            "documents",
            "query",
            "top_n",
            "dimensions",
            "instruction",
        }:
            raise _reject(400, "invalid_request_error", "请使用顶层参数提供模型和检索输入")
    if mode == "rerank":
        _check_documents(data, minimum("gw_max_documents"))
    if mode == "embedding":
        dimensions = {i.get("gw_dimensions") for i in managed}
        if len(dimensions) > 1:
            raise _reject(503, "model_unavailable", "向量维度正在同步，请稍后重试")
        _check_embeddings(data, minimum("gw_dimensions"))
    limit = minimum("gw_context_tokens")
    if limit:
        _check_context(model, data, limit, mode)
    return mode != "chat"
