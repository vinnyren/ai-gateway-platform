"""固定测试用例、上游观测和结果判定。仅输出白名单字段，不输出模型正文。"""

import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from gw_domain.catalog import EXPERIMENT_PREFIX


@dataclass(frozen=True)
class Model:
    alias: str
    requested: str
    provider: Literal["ARK", "QF"]
    embedding: bool = False

    @property
    def route(self) -> str:
        return EXPERIMENT_PREFIX + self.alias


DEFAULT_MODELS = (
    Model("ernie-preview", "ernie-5.5-flash-preview", "QF"),
    Model("ark-1214", "deepseek-v4-1-flash-1214", "ARK"),
    Model("ernie-light", "ernie-light-dt-1.0", "QF"),
    Model("ark-glm", "glm-5.3", "ARK"),
)
MODELS = DEFAULT_MODELS


@dataclass(frozen=True)
class Case:
    name: str
    prompt: str
    expected: dict[str, Any]

    def request(self, model: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": self.prompt}],
            "max_tokens": 1024,
            "stream": self.name == "stream",
        }
        if body["stream"]:
            body["stream_options"] = {"include_usage": True}
        return body


CASES = (
    Case(
        "json",
        "仅输出严格 JSON，不加代码块。处理三笔流水：充值 50.00 元，消费 12.35 元，"
        "退款到账 2.10 元。仅返回 balance_fen（整数，单位分）、count（整数）两个字段。",
        {"balance_fen": 3975, "count": 3},
    ),
    Case(
        "stream",
        "以请求编号去重，重复的编号保留首次结果。记录依次为 a:200、b:429、b:200、"
        "c:503、d:204。仅输出严格 JSON，字段 success（2xx 数量）、retry（429 或 5xx "
        "的编号数组，按首次出现顺序）。不要代码块。",
        {"success": 2, "retry": ["b", "c"]},
    ),
    Case(
        "logic",
        "网关依次接收 40、55、20、10 单位的请求。总预算 100，超预算单笔拒绝，不扣款，"
        "后续继续。只输出严格 JSON，字段 accepted（通过的金额数组，按原顺序）"
        "和 remaining（整数）。",
        {"accepted": [40, 55], "remaining": 5},
    ),
)


@dataclass
class Observation:
    model: Model
    case: Case
    status: int | None = None
    upstream: str | None = None
    inconsistent: bool = False
    claimed: bool = False
    done: bool = False
    upstream_usage: dict[str, int] | None = None
    started_ns: int | None = None
    ended_ns: int | None = None
    reply: str = ""

    def observe(self, item: dict[str, Any], private: tuple[str, ...]) -> None:
        # 网关会重写 model。版本只能来自直接上游，同一请求多个不同版本也不能通过。
        usage = item.get("usage")
        if isinstance(usage, dict):
            keys = ("prompt_tokens", "completion_tokens", "total_tokens")
            if all(type(usage.get(k)) is int and 0 <= usage[k] <= 10**9 for k in keys):
                self.upstream_usage = {k: usage[k] for k in keys}
        name = item.get("model")
        if name is None:
            return
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"(?:deepseek|ernie|glm)[a-z0-9.-]{1,70}", name, re.ASCII | re.I)
            or any(secret in name for secret in private)
            or (self.upstream is not None and self.upstream != name)
        ):
            self.inconsistent = True
        else:
            self.upstream = name


def result(obs: Observation, *, live: bool) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "mode": "live" if live else "dry_run",
        "provider": obs.model.provider,
        "alias": obs.model.alias,
        "route": obs.model.route,
        "requested": obs.model.requested,
        "upstream": None,
        "case": obs.case.name,
        "at": time.time(),
        "http": None,
        "upstream_http": None,
        "ms": None,
        "first_ms": None,
        "usage": None,
        "finish": None,
        "done": None,
        "pass": False,
        "reason": "not_run",
    }


def _frames(response: httpx.Response, row: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if row["case"] != "stream":
        yield json.loads(response.read())
        return
    row["done"] = False
    for line in response.iter_lines():
        if line.startswith("data:"):
            data = line.removeprefix("data:").strip()
            if data == "[DONE]":
                row["done"] = True
                return
            if data:
                yield json.loads(data)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate JSON field")
    return values


def _read(
    response: httpx.Response, row: dict[str, Any], case: Case, start: float, obs: Observation
) -> str:
    chunks = []
    for frame in _frames(response, row):
        if not isinstance(frame, dict) or "error" in frame:
            return "invalid_response"
        usage = frame.get("usage")
        if usage is not None:
            keys = ("prompt_tokens", "completion_tokens", "total_tokens")
            if not isinstance(usage, dict) or not all(
                type(usage.get(k)) is int and 0 <= usage[k] <= 10**9 for k in keys
            ):
                return "invalid_usage"
            if usage["prompt_tokens"] + usage["completion_tokens"] != usage["total_tokens"]:
                return "invalid_usage"
            row["usage"] = {k: usage[k] for k in keys}
        for choice in frame.get("choices", []):
            msg = choice.get("delta") or choice.get("message") or {}
            content = msg.get("content")
            if content:
                if case.name == "stream" and row["first_ms"] is None:
                    row["first_ms"] = round((time.perf_counter() - start) * 1000)
                chunks.append(content)
            finish = choice.get("finish_reason")
            if finish is not None:
                if finish not in ("stop", "length", "content_filter"):
                    return "invalid_response"
                row["finish"] = finish
    if row["done"] is False:
        return "incomplete_stream"
    if row["finish"] != "stop":
        return "invalid_response"
    if row["usage"] is None:
        return "invalid_usage"
    parsed = json.loads("".join(chunks), object_pairs_hook=_unique)
    # 序列化再比较，避免 Python 把布尔值、浮点数误判为整数。
    if json.dumps(parsed, sort_keys=True) != json.dumps(case.expected, sort_keys=True):
        return "answer_mismatch"
    obs.reply = json.dumps(parsed, ensure_ascii=False)
    return "ok"


def measure(client: httpx.Client, obs: Observation) -> dict[str, Any]:
    row = result(obs, live=True)
    before = time.time_ns()
    start = time.perf_counter()
    try:
        body = obs.case.request(obs.model.route)
        with client.stream("POST", "/v1/chat/completions", json=body) as response:
            row["http"] = response.status_code
            reason = (
                _read(response, row, obs.case, start, obs)
                if response.status_code == 200
                else "gateway_http_error"
            )
    except httpx.HTTPError:
        reason = "transport_error"
    except (ValueError, AttributeError, TypeError, RecursionError):
        reason = "invalid_response"
    row["ms"] = round((time.perf_counter() - start) * 1000)
    row["upstream_http"] = obs.status
    row["upstream"] = None if obs.inconsistent else obs.upstream
    if row["done"] is True and not obs.done:
        # 网关可能自补 [DONE]，流式成功必须两端都正常收尾。
        row["done"] = False
        if reason == "ok":
            reason = "incomplete_stream"
    if 429 in (obs.status, row["http"]):
        reason = "rate_limited"
    elif obs.status is not None and obs.status != 200:
        reason = "upstream_http_error"
    elif row["upstream"] and row["upstream"] != obs.model.requested:
        reason = "version_mismatch"
    elif reason == "ok" and (not row["upstream"] or obs.status is None):
        reason = "upstream_unknown"
    if obs.started_ns and not obs.ended_ns and reason == "ok":
        reason = "incomplete_stream"
    if obs.started_ns and obs.ended_ns:
        row["gateway_ns"] = [before, time.time_ns()]
        row["upstream_ns"] = [obs.started_ns, obs.ended_ns]
        row["upstream_usage"] = obs.upstream_usage
        if reason == "ok" and (not obs.upstream_usage or obs.upstream_usage != row["usage"]):
            reason = "invalid_usage"
    row["reason"] = reason
    row["pass"] = reason == "ok"
    return row
