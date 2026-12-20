"""离线预检和网关热路径共用对话字段约束。内容转换仍由渠道适配器负责。"""

from typing import Any


def _positive_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _text_parts(value: Any) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(
            isinstance(v, dict) and v.get("type") == "text" and isinstance(v.get("text"), str)
            for v in value
        )
    )


def _check_tools(data: dict[str, Any], anthropic: bool) -> None:
    tools = data.get("tools")
    choice = data.get("tool_choice")
    if tools is not None and not isinstance(tools, list):
        raise ValueError("工具列表应为数组")
    names: set[str] = set()
    for tool in tools or ():
        if not isinstance(tool, dict):
            raise ValueError("工具条目须包含类型和名称")
        if not anthropic and tool.get("type") != "function":
            if not _positive_text(tool.get("type")):
                raise ValueError("请指定工具类型")
            continue
        spec = tool if anthropic else tool.get("function")
        if not isinstance(spec, dict) or not _positive_text(spec.get("name")):
            raise ValueError("请指定工具名称")
        if spec["name"] in names:
            raise ValueError("同一请求工具名称不可重复")
        names.add(spec["name"])
        schema = spec.get("input_schema" if anthropic else "parameters")
        if schema is not None and not isinstance(schema, dict):
            raise ValueError("工具参数定义应为对象")
    if choice is None:
        return
    if not anthropic and isinstance(choice, str):
        if choice not in ("auto", "none", "required"):
            raise ValueError("工具选择方式不受支持")
        if choice == "required" and not tools:
            raise ValueError("要求调用工具时须指定工具列表")
        return
    if not isinstance(choice, dict) or not _positive_text(choice.get("type")):
        raise ValueError("请核对当前协议的工具选择方式")
    if anthropic and choice["type"] not in ("auto", "any", "tool", "none"):
        raise ValueError("Anthropic 不支持该工具选择方式")
    if anthropic and choice["type"] == "any" and not tools:
        raise ValueError("要求调用工具时须指定工具列表")
    if choice["type"] == ("tool" if anthropic else "function"):
        selected = choice if anthropic else choice.get("function")
        if (
            not isinstance(selected, dict)
            or not _positive_text(selected.get("name"))
            or selected["name"] not in names
        ):
            raise ValueError("指定的工具未在当前请求中声明")


def _check_format(data: dict[str, Any]) -> None:
    fmt = data.get("response_format")
    if fmt is None:
        return
    if not isinstance(fmt, dict) or fmt.get("type") not in ("text", "json_object", "json_schema"):
        raise ValueError("输出格式应选择文本、JSON 对象或 JSON Schema")
    if fmt["type"] == "json_schema":
        spec = fmt.get("json_schema")
        if (
            not isinstance(spec, dict)
            or not _positive_text(spec.get("name"))
            or not isinstance(spec.get("schema"), dict)
        ):
            raise ValueError("结构化输出须提供名称和 Schema 定义")


_OUTPUT_FIELDS = {"max_tokens", "max_completion_tokens", "max_output_tokens"}


def normalize_chat(data: dict[str, Any], call_type: str, default_output: int = 0) -> None:
    anthropic = call_type in ("anthropic_messages", "aanthropic_messages", "messages")
    if default_output and not any(data.get(k) is not None for k in _OUTPUT_FIELDS):
        field = "max_output_tokens" if call_type in ("responses", "aresponses") else "max_tokens"
        data[field] = default_output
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
            "stop_sequences",
            "output_config",
            "output_format",
            "drop_params",
            "api_base",
            "api_key",
            "custom_llm_provider",
            "request_timeout",
            "fallbacks",
            "tool_choice",
            "response_format",
            "timeout",
            "max_retries",
        }
    ):
        raise ValueError("受管参数必须使用顶层字段")
    if data.get("stream") is not None and type(data["stream"]) is not bool:
        raise ValueError("stream 必须为布尔值")
    if data.get("stream") is None:
        data["stream"] = False
    if call_type in ("responses", "aresponses"):
        if not data.get("input") and not data.get("previous_response_id"):
            raise ValueError("请提供 input 或上一轮响应 ID")
    elif call_type in ("text_completion", "atext_completion"):
        if not data.get("prompt"):
            raise ValueError("请提供非空 prompt")
    else:
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("请提供非空 messages 数组")
        for msg in messages:
            if not isinstance(msg, dict) or msg.get("role") not in (
                "user",
                "assistant",
                "system",
                "developer",
                "tool",
                "function",
            ):
                raise ValueError("请检查消息和角色")
            body = msg.get("content")
            if not (
                isinstance(body, str)
                or (isinstance(body, list) and body and all(isinstance(v, dict) for v in body))
                or (
                    msg["role"] == "assistant"
                    and (msg.get("tool_calls") or msg.get("function_call"))
                )
            ):
                raise ValueError("消息应包含文本、内容块或工具调用")
    if anthropic:
        if (
            data.get("max_completion_tokens") is not None
            or data.get("max_output_tokens") is not None
        ):
            raise ValueError("Anthropic 消息接口请使用 max_tokens")
        if data.get("stop") is not None:
            raise ValueError("Anthropic 消息接口请使用 stop_sequences")
        if data.get("response_format") is not None:
            raise ValueError("Anthropic 消息接口请使用 output_config.format")
        if any(m["role"] not in ("user", "assistant") for m in data["messages"]):
            raise ValueError("Anthropic 消息仅接受用户或助手角色，系统提示请使用 system")
        system = data.get("system")
        if system is not None and not (isinstance(system, str) or _text_parts(system)):
            raise ValueError("系统提示请使用文本或文本块数组")
    if data.get("drop_params"):
        raise ValueError("不能静默忽略模型不支持的参数")
    if call_type in ("completion", "acompletion") or anthropic:
        _check_tools(data, anthropic)
        _check_format(data)
    bounds = [data[k] for k in _OUTPUT_FIELDS if data.get(k) is not None]
    if len(bounds) > 1 or any(type(v) is not int or not 1 <= v <= 2**31 - 1 for v in bounds):
        raise ValueError("输出上限只允许指定一个正整数")
    count = data.get("n")
    if count is not None and (type(count) is not int or not 1 <= count <= 128):
        raise ValueError("n 应为 1 到 128 之间的整数")
    for name, high in (("temperature", 1 if anthropic else 2), ("top_p", 1)):
        value = data.get(name)
        if value is not None and (type(value) not in (int, float) or not 0 <= value <= high):
            raise ValueError(f"{name} 应为 0 到 {high} 之间的数值")
    if anthropic:
        sequences = data.get("stop_sequences")
        if sequences is not None and not (
            isinstance(sequences, list) and sequences and all(map(_positive_text, sequences))
        ):
            raise ValueError("stop_sequences 应为非空文本数组")
    stop = data.get("stop")
    if stop is not None and not (
        _positive_text(stop) or (isinstance(stop, list) and stop and all(map(_positive_text, stop)))
    ):
        raise ValueError("stop 应为非空文本或文本数组")


GOOGLE_TEXT = ("agenerate_content", "generate_content")


def google_parts(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data.get("contents")
    if not isinstance(rows, list) or not rows:
        raise ValueError("请在 contents 中填写一条或多条文本消息")
    system = data.get("systemInstruction")
    parts = []
    for row in ([system] if system is not None else []) + rows:
        if (
            not isinstance(row, dict)
            or row.keys() - {"role", "parts"}
            or row.get("role", "user") not in ("user", "model", "system")
            or not isinstance(row.get("parts"), list)
            or not row["parts"]
        ):
            raise ValueError("请使用 Google 原生消息和文本分段格式")
        for part in row["parts"]:
            if (
                not isinstance(part, dict)
                or set(part) != {"text"}
                or not _positive_text(part["text"])
            ):
                raise ValueError("Google 原生入口仅接受非空文本分段")
            parts.append(part)
    return parts


def normalize_google(data: dict[str, Any], default_output: int = 0) -> None:
    """Google 原生单候选文本。只在网关准入阶段投影输入与上限，返回上游前移除。"""
    if any(
        data.get(k) is not None
        for k in (
            "config",
            "generation_config",
            "max_output_tokens",
            "max_tokens",
            "max_completion_tokens",
            "system_instruction",
            "tools",
            "toolConfig",
            "tool_config",
            "messages",
            "prompt",
            "input",
            "cachedContent",
            "cached_content",
            "extra_body",
            "extra_query",
            "response_format",
            "mock_response",
        )
    ) or data.get("stream") not in (None, False):
        raise ValueError("Google 原生入口仅支持非流式文本，请将生成选项放在 generationConfig")
    parts = google_parts(data)
    config = data.setdefault("generationConfig", {})
    if not isinstance(config, dict) or config.keys() - {
        "temperature",
        "topP",
        "topK",
        "maxOutputTokens",
        "stopSequences",
        "candidateCount",
    }:
        raise ValueError("请仅填写温度、采样、停止序列、单候选和输出上限")
    count = config.get("candidateCount", 1)
    if type(count) is not int or count != 1:
        raise ValueError("Google 原生入口仅支持单个候选")
    for field, bound in (("temperature", 2), ("topP", 1)):
        if field in config and (
            type(config[field]) not in (int, float) or not 0 <= config[field] <= bound
        ):
            raise ValueError(f"{field} 应为 0 到 {bound} 之间的数值")
    if "topK" in config and (type(config["topK"]) is not int or config["topK"] < 1):
        raise ValueError("topK 必须为正整数")
    stops = config.get("stopSequences")
    if stops is not None and not (
        isinstance(stops, list) and 1 <= len(stops) <= 5 and all(map(_positive_text, stops))
    ):
        raise ValueError("请填写 1 至 5 个非空停止序列")
    n = config.setdefault("maxOutputTokens", default_output)
    if type(n) is not int or not 1 <= n <= 1_000_000:
        raise ValueError("Google 原生入口需要输出上限，请填写 1 至 1000000 的整数")
    data["input"] = [p["text"] for p in parts]
    data["max_output_tokens"] = n


def finish_google(data: dict[str, Any]) -> None:
    # 准入审核可能已替换敏感文本。只使用审核后的文本更新对应原生片段。
    for part, text in zip(google_parts(data), data.pop("input"), strict=True):
        part["text"] = text
    data.pop("max_output_tokens")
