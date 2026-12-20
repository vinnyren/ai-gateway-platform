"""Google 原生文本输出沿用平台审核和项目实际用量核销。"""

from types import SimpleNamespace
from typing import Any

from gateway_ext.billing import _reject
from gateway_ext.moderation import CONTENT_FILTER, ModerationGate
from gateway_ext.project_budget import ProjectBudget


def _field(response: Any, name: str) -> Any:
    return response.get(name) if isinstance(response, dict) else getattr(response, name, None)


async def verify(
    gate: ModerationGate,
    auth: Any,
    data: dict[str, Any],
    response: Any,
    project: ProjectBudget | None,
) -> None:
    usage = _field(response, "usageMetadata")
    if (
        not isinstance(usage, dict)
        or not all(
            type(usage.get(k, 0)) is int and usage.get(k, 0) >= 0
            for k in ("promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount")
        )
        or not usage.get("promptTokenCount")
    ):
        raise _reject(502, "usage_unverified", "上游未返回可核验的 Google 文本用量")
    if project:
        await project.settle(
            SimpleNamespace(
                usage={
                    "prompt_tokens": usage["promptTokenCount"],
                    "completion_tokens": usage.get("candidatesTokenCount", 0)
                    + usage.get("thoughtsTokenCount", 0),
                }
            )
        )
    candidates = _field(response, "candidates") or []
    if not isinstance(candidates, list) or len(candidates) > 1:
        raise _reject(502, "invalid_response", "上游未返回单候选文本")
    for candidate in candidates:
        parts = _field(_field(candidate, "content"), "parts") or []
        if not isinstance(parts, list) or not all(
            isinstance(p, dict)
            and not p.keys() - {"text", "thought", "thoughtSignature"}
            and isinstance(p.get("text"), str)
            for p in parts
        ):
            raise _reject(502, "invalid_response", "上游返回了非文本内容")
        if not parts:
            continue
        # 合并片段后审核，避免关键词从分段间隙漏出。脱敏时不能保留任何原始分段。
        text = "".join(p["text"] for p in parts)
        choice = SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=None)
        await gate.check_output(auth, data, SimpleNamespace(choices=[choice]))
        if choice.finish_reason == CONTENT_FILTER:
            raise _reject(400, "content_policy_violation", "Google 输出未通过内容审核")
        if choice.message.content != text:
            parts[:] = [{"text": choice.message.content}]
