"""按受信的服务别名管理 LiteLLM OSS。没有通用转发入口，不保存代理返回的凭据。"""

import asyncio
import hashlib
import json
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from portal_api.settings import Settings

Family = Literal["guard", "policy", "mcp", "agent", "toolset", "pass"]
Provider = Literal["litellm_content_filter", "presidio", "generic_guardrail_api", "llm_as_a_judge"]
# 读写路径不同，所有路径由服务端选择。
ENDPOINTS = {
    "guard": "/v2/guardrails/list",
    "policy": "/policies/list",
    "mcp": "/v1/mcp/server",
    "agent": "/v1/agents",
    "toolset": "/v1/mcp/toolset",
    "pass": "/config/pass_through_endpoint",
}
ID = {
    "guard": "guardrail_id",
    "policy": "policy_id",
    "agent": "agent_id",
    "mcp": "server_id",
    "toolset": "toolset_id",
    "pass": "id",
}
NAME = {
    "guard": "guardrail_name",
    "policy": "policy_name",
    "agent": "agent_name",
    "mcp": "server_name",
    "toolset": "toolset_name",
    "pass": "path",
}
SAFE = re.compile(r"[A-Za-z0-9_-]{1,100}")
TOOL = re.compile(r"[a-zA-Z0-9_.:-]{1,128}")


class ResourceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    family: Family
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{1,49}$")
    target: str = ""
    description: str = Field(default="", max_length=300)
    active: bool = False
    rpm: int = Field(default=60, ge=1, le=1000000)
    tpm: int = Field(default=200000, ge=1, le=1000000000)
    timeout: int = Field(default=30, ge=1, le=300)
    parallel: int = Field(default=5, ge=1, le=1000)
    transport: Literal["http", "sse"] = "http"
    tools: list[str] = Field(default_factory=list, max_length=100)
    group: str = Field(default="internal", pattern=r"^[A-Za-z][A-Za-z0-9_]{0,47}$")
    method: Literal["GET", "POST", "PUT", "PATCH"] = "POST"
    unit_cost: float = Field(default=0, ge=0, le=1000, allow_inf_nan=False)
    provider: Provider = "litellm_content_filter"
    mode: Literal["pre_call", "post_call", "during_call", "logging_only"] = "pre_call"
    scope: Literal["both", "streaming", "non_streaming"] = "both"
    skip_system: bool = False
    skip_tool: bool = False
    action: Literal["BLOCK", "MASK"] = "BLOCK"
    guards: list[str] = Field(default_factory=list, max_length=20)
    terms: list[str] = Field(default_factory=list, max_length=100)
    anonymizer: str = ""
    threshold: float = Field(default=0.8, ge=0, le=1, allow_inf_nan=False)
    judge: str = Field(default="", max_length=100)
    signal: int | None = Field(default=None, ge=1)


class ResourceChange(BaseModel):
    spec: ResourceSpec
    revision: str = Field(default="", max_length=64)
    note: str = Field(min_length=1, max_length=200, pattern=r"\S")


class ResourceOut(BaseModel):
    _verified: bool = PrivateAttr(default=False)
    family: Family
    name: str
    identifier: str
    revision: str
    summary: str
    status: str = ""
    counters: dict[str, float] = Field(default_factory=dict)
    references: list[str] = Field(default_factory=list)
    managed: bool = False
    drift: bool = False
    spec: ResourceSpec | None = None


class GatewayStatus(BaseModel):
    objects: list[ResourceOut]
    targets: list[str]
    checks: dict[str, str]
    metrics: dict[str, float]
    tools: list[str]
    sample: bool


def references(settings: Settings) -> dict[str, str]:
    refs = dict(settings.gateway_targets)
    if settings.env == "e2e":
        for name in (
            "mcp.search",
            "agent.assistant",
            "pass.catalog",
            "guard.service",
            "guard.mask",
        ):
            refs.setdefault(name, "https://demo.invalid/" + name)
    result = {}
    for name, endpoint in refs.items():
        url = urlsplit(endpoint)
        if (
            url.scheme == "https"
            and url.hostname
            and not url.username
            and not url.password
            and not url.fragment
            and not url.query
            and re.fullmatch(r"(mcp|agent|pass|guard)\.[\w.-]{1,60}", name)
        ):
            result[name] = endpoint
    return result


def _bad(detail: str) -> HTTPException:
    return HTTPException(422, detail)


def payload(s: ResourceSpec, targets: dict[str, str]) -> dict[str, Any]:
    name = "gw_" + s.name

    def target(key: str) -> str:
        if not key.startswith(s.family + ".") or key not in targets:
            raise _bad("请选择部署管理员预先登记的同类服务地址")
        return targets[key]

    if s.family == "policy":
        if not s.guards or any(not SAFE.fullmatch(g) for g in s.guards):
            raise _bad("请选择至少一条已发布护栏")
        return dict(
            policy_name=name,
            guardrails_add=list(dict.fromkeys(s.guards)),
            description=s.description,
        )
    if s.family in ("mcp", "toolset"):
        if not s.tools or any(not TOOL.fullmatch(t) for t in s.tools):
            raise _bad("请填写明确授权的工具，不允许通配符")
        if s.family == "toolset":
            if not SAFE.fullmatch(s.target):
                raise _bad("请选择已登记的 MCP 服务")
            return dict(
                toolset_name=name,
                description=s.description,
                tools=[dict(server_id=s.target, tool_name=t) for t in s.tools],
            )
        return dict(
            server_name=name,
            alias=name,
            url=target(s.target),
            transport=s.transport,
            allowed_tools=s.tools,
            mcp_access_groups=[s.group],
            allow_all_keys=False,
            description=s.description,
            rpm=s.rpm,
            timeout=s.timeout,
            max_concurrent_requests=s.parallel,
            available_on_public_internet=False,
        )
    if s.family == "agent":
        return dict(
            agent_name=name,
            agent_card_params=dict(
                name=name, url=target(s.target), description=s.description, version="1.0.0"
            ),
            litellm_params={},
            enabled=s.active,
            rpm_limit=s.rpm,
            tpm_limit=s.tpm,
        )
    if s.family == "pass":
        return dict(
            path="/portal-proxy/" + s.name,
            target=target(s.target),
            auth=True,
            include_subpath=False,
            methods=[s.method],
            timeout=s.timeout,
            cost_per_request=s.unit_cost,
            display_name=s.description or s.name,
        )
    params: dict[str, Any] = dict(
        guardrail=s.provider,
        mode=s.mode,
        default_on=s.active,
        stream_scope=s.scope,
        skip_system_message_in_guardrail=s.skip_system,
        skip_tool_message_in_guardrail=s.skip_tool,
    )
    terms = list(dict.fromkeys(t.strip() for t in s.terms))
    if s.provider in ("presidio", "litellm_content_filter") and (
        not terms or any(not 1 <= len(t) <= 120 for t in terms)
    ):
        raise _bad("请输入长度为 1 至 120 的关键字或实体")
    if s.provider == "litellm_content_filter":
        params["blocked_words"] = [dict(keyword=t, action=s.action) for t in terms]
    elif s.provider == "presidio":
        if not all(re.fullmatch("[A-Z_0-9]{2,60}", t) for t in terms):
            raise _bad("PII 实体名称需使用大写英文，例如 EMAIL_ADDRESS")
        params.update(
            presidio_analyzer_api_base=target(s.target),
            presidio_anonymizer_api_base=target(s.anonymizer),
            pii_entities_config=dict.fromkeys(terms, s.action),
            presidio_score_thresholds=dict.fromkeys(terms, s.threshold),
        )
    elif s.provider == "generic_guardrail_api":
        params["api_base"] = target(s.target)
    else:
        if not s.judge or not s.description:
            raise _bad("评审模型与评审准则均为必填项")
        params.update(
            judge_model=s.judge,
            criteria=[{"name": "screen", "description": s.description, "weight": 100.0}],
            overall_threshold=s.threshold * 100,
            on_failure="log" if s.mode == "logging_only" else "block",
        )
    return {"guardrail": dict(guardrail_name=name, litellm_params=params)}


def parse(family: Family, remote: dict[str, Any]) -> ResourceOut:
    identifier = str(remote.get(ID[family]) or "")
    name = str(remote.get(NAME[family]) or remote.get("alias") or identifier)
    summary = ""
    refs = []
    if family == "policy":
        refs = [
            g
            for g in remote.get("guardrails_add") or []
            if isinstance(g, str) and SAFE.fullmatch(g)
        ]
        summary = f"{len(refs)} 项护栏 · v{remote.get('version_number') or 1}"
    elif family == "guard":
        params = remote.get("litellm_params") or {}
        provider = re.sub("[^a-z0-9_]", "", str(params.get("guardrail", "")))[:62]
        mode = str(params.get("mode", ""))
        if not re.fullmatch(r"[a-z_\[\]', ]{1,80}", mode):
            mode = "组合"
        summary = f"{provider} · {mode} · " + ("默认启用" if params.get("default_on") else "按需")
    elif family == "agent":
        summary = (
            "已启用" if remote.get("enabled") else "已停用"
        ) + f" · RPM {remote.get('rpm_limit') or '—'}"
    elif family == "pass":
        summary = "需认证" if remote.get("auth") else "未要求认证"
    else:
        if family == "toolset":
            refs = [
                str(t["server_id"])
                for t in remote.get("tools") or []
                if isinstance(t, dict) and "server_id" in t
            ]
        n = len(remote.get("tools" if family == "toolset" else "allowed_tools") or [])
        summary = f"{n} 项工具" if n else "未列出工具范围"
    # 排除会随调用变化的运行字段。
    fields = {
        k: v
        for k, v in remote.items()
        if k
        not in (
            "spend",
            "health",
            "last_used",
            "last_health_check",
            "updated_at",
            "status",
            "health_status",
        )
    }
    digest = hashlib.sha256(json.dumps(fields, sort_keys=True, default=str).encode()).hexdigest()
    return ResourceOut(
        family=family,
        name=name[:150],
        identifier=identifier[:100],
        revision=digest,
        summary=summary,
        references=refs,
    )


async def remote_call(admin: LiteLLMAdmin, method: str, path: str, **kwargs: Any) -> Any:
    try:
        async with asyncio.timeout(10):
            return await admin._call(method, path, **kwargs)
    except LiteLLMAdminError as exc:
        raise HTTPException(502, f"网关拒绝或不可达（{exc.status}），请刷新回读") from exc
    except (TimeoutError, ValueError) as exc:
        raise HTTPException(502, "网关应答超时或格式异常，请刷新回读") from exc


def _matches(actual: Any, expected: Any) -> bool:
    # 代理可以补充元数据，但工具范围、顺序、端点及关键开关必须满足下发值。
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            k in actual and _matches(actual[k], v) for k, v in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(_matches(a, b) for a, b in zip(actual, expected, strict=True))
        )
    if expected == "" and actual is None:
        return True
    if isinstance(expected, bool):
        return actual is expected
    return bool(actual == expected)


async def rows(
    admin: LiteLLMAdmin, family: Family, expected: dict[str, Any] | None = None
) -> list[ResourceOut]:
    data = await remote_call(admin, "GET", ENDPOINTS[family])
    if isinstance(data, dict):
        data = data.get({"guard": "guardrails", "policy": "policies"}.get(family, "endpoints"))
    if not isinstance(data, list):
        raise HTTPException(502, "网关返回结构不兼容")
    items = []
    for r in data:
        if not isinstance(r, dict):
            continue
        row = parse(family, r)
        if expected:
            row._verified = _matches(r, expected.get("guardrail", expected))
        items.append(row)
    return items


async def project(
    admin: LiteLLMAdmin,
    s: ResourceSpec,
    body: dict[str, Any],
    current: ResourceOut | None,
    delete: bool = False,
) -> None:
    family = s.family
    path = {"policy": "/policies", "guard": "/guardrails"}.get(family, ENDPOINTS[family])
    method = "POST"
    if current:
        identity = current.identifier
        if not SAFE.fullmatch(identity):
            raise HTTPException(409, "资源编号无效")
        if delete:
            if family == "pass":
                await remote_call(admin, "DELETE", path, params={"endpoint_id": identity})
            else:
                await remote_call(admin, "DELETE", path + "/" + identity)
            return
        if family == "policy":
            raise HTTPException(409, "生效中的策略组不支持直接改写，请新建具名版本")
        if family in ("agent", "guard", "pass"):
            path += "/" + identity
            if family != "pass":
                method = "PUT"
            if family == "guard":
                body["guardrail"]["guardrail_id"] = identity
        else:
            method = "PUT"
            body[ID[family]] = identity
    await remote_call(admin, method, path, json=body)
