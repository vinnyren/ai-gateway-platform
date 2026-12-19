"""网关管理域。目录仅供检索，实际写操作有独立的权限和参数约束。"""

import asyncio
from typing import Literal, cast

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from gw_domain.catalog import ComplianceLevel, ModelKind
from portal_api import audit
from portal_api import gateway_resources as gw
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.models import AuditLog, Channel, ChannelStatus

router = APIRouter(prefix="/api/v1/gateway")


async def access(
    request: Request, session: SessionDep, principal: PrincipalDep, *, write: bool = False
) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限授权员工")
    await require(request, session, principal, None, "integration", "read")
    if write:
        await require(request, session, principal, None, "integration", "manage")


class GatewayOperation(BaseModel):
    path: str
    verb: str
    group: str
    summary: str
    fields: list[str]


class GatewayIndex(BaseModel):
    version: str
    items: list[GatewayOperation]


@router.get("/inventory")
async def inventory(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> GatewayIndex:
    await access(request, session, principal)
    schema = await gw.remote_call(admin, "GET", "/openapi.json")
    models = schema.get("components", {}).get("schemas", {})
    operations = []
    for path, ops in schema["paths"].items():
        for verb, meta in ops.items():
            if verb not in ("get", "post", "patch", "put", "delete", "head", "options"):
                continue
            body = (
                meta.get("requestBody", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {})
            )
            fields = models.get(body.get("$ref", "").split("/")[-1], body).get("properties", {})
            args = [
                f["name"] for f in meta.get("parameters", []) if f.get("in") in ("query", "path")
            ]
            operations.append(
                GatewayOperation(
                    path=path,
                    verb=verb.upper(),
                    group=(meta.get("tags") or ["其他"])[0],
                    summary=meta.get("summary") or "",
                    fields=[*args, *fields],
                )
            )
    await audit.append(session, actor, "gateway.inventory", "gateway", "schema")
    await session.commit()
    return GatewayIndex(version=schema.get("info", {}).get("version", "—"), items=operations)


async def _attach(session: SessionDep, items: list[gw.ResourceOut]) -> None:
    stmt = (
        select(AuditLog)
        .where(
            AuditLog.resource_type == "gateway_config",
            AuditLog.resource_id.in_([i.family + ":" + i.name for i in items]),
        )
        .distinct(AuditLog.resource_id)
        .order_by(AuditLog.resource_id, AuditLog.id.desc())
    )
    latest: dict[str, AuditLog] = {}
    for record in await session.scalars(stmt):
        latest.setdefault(record.resource_id, record)
    for item in items:
        entry = latest.get(item.family + ":" + item.name)
        if entry and entry.after and entry.after.get("id") == item.identifier:
            item.managed = True
            item.spec = gw.ResourceSpec.model_validate(entry.after["spec"])
            item.drift = item.revision != entry.after["revision"]


@router.get("/resources")
async def resources(
    request: Request,
    response: Response,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> gw.GatewayStatus:
    await access(request, session, principal)
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    out = gw.GatewayStatus(
        objects=[],
        targets=sorted(gw.references(settings)),
        checks={},
        metrics={},
        tools=[],
        sample=settings.env == "e2e",
    )

    async def probe(group: str, path: str) -> None:
        try:
            if group in gw.ENDPOINTS:
                out.objects.extend(await gw.rows(admin, cast(gw.Family, group)))
            else:
                data = await gw.remote_call(admin, "GET", path)
                if group == "tools":
                    out.tools = sorted(
                        {
                            t["name"]
                            for t in data.get("tools", [])
                            if gw.TOOL.fullmatch(t.get("name", ""))
                        }
                    )
                elif group == "health":
                    out.checks[group] = str(data.get("status", "unknown"))[:30]
                    return
                elif group == "servers":
                    out.metrics["live_servers"] = sum(
                        1 for r in data if r.get("status") == "healthy"
                    )
                else:
                    for k in (
                        "in_flight_requests",
                        "admitted_requests",
                        "queued_requests",
                        "rejected_requests",
                        "totalRequests",
                        "totalBlocked",
                        "passRate",
                        "totalCost",
                        "total_models",
                    ):
                        if type(data.get(k)) in (int, float):
                            out.metrics[k] = data[k]
            out.checks[group] = "ok"
        except (HTTPException, ValueError, TypeError, KeyError, AttributeError):
            out.checks[group] = "unavailable"

    await asyncio.gather(
        *(
            probe(k, v)
            for k, v in {
                **gw.ENDPOINTS,
                "health": "/health/readiness",
                "backlog": "/health/backlog",
                "guard_usage": "/guardrails/usage/overview",
                "models": "/health/latest",
                "servers": "/v1/mcp/server/health",
                "tools": "/v1/mcp/tools",
            }.items()
        )
    )
    await _attach(session, out.objects)
    out.objects.sort(key=lambda item: (item.family, item.name))
    await audit.append(session, actor, "gateway.read", "gateway", "inventory")
    await session.commit()
    return out


class ResourceResult(BaseModel):
    state: Literal["published", "retired", "uncertain"]
    text: str


@router.put("/resources")
async def save_resource(
    change: gw.ResourceChange,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
    retire: bool = False,
) -> ResourceResult:
    await access(request, session, principal, write=True)
    spec = change.spec
    family = spec.family
    name = "/portal-proxy/" + spec.name if family == "pass" else "gw_" + spec.name
    key = family + ":" + name
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "gw:" + key})
    current = next((r for r in await gw.rows(admin, family) if r.name == name), None)
    if current:
        await _attach(session, [current])
        if not current.managed or change.revision != current.revision:
            raise HTTPException(409, "配置已变更或不由本平台管理，请刷新再操作")
    elif change.revision or retire:
        raise HTTPException(409, "远程资源已不存在，请刷新")
    if spec.signal and not retire:
        await require(request, session, principal, None, "observability", "read")
        if (
            family != "guard"
            or not request.app.state.settings.internal_control_enabled
            or not await session.scalar(
                text("SELECT id FROM lens_signal WHERE id=:id"), {"id": spec.signal}
            )
        ):
            raise HTTPException(422, "信号不存在或当前租户未启用组织洞察")
    body = {} if retire else gw.payload(spec, gw.references(request.app.state.settings))
    if (
        not retire
        and family == "guard"
        and spec.provider == "llm_as_a_judge"
        and not await session.scalar(
            select(Channel.id).where(
                Channel.status == ChannelStatus.ACTIVE,
                Channel.model == spec.judge,
                Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
                Channel.model_kind.in_([ModelKind.LARGE_CHAT, ModelKind.SMALL_CHAT]),
            )
        )
    ):
        raise HTTPException(422, "请使用已启用的非实验对话模型进行评审")
    if not retire and family == "toolset":
        servers = await gw.rows(admin, "mcp")
        await _attach(session, servers)
        match = next(
            (r for r in servers if r.identifier == spec.target and r.managed and not r.drift), None
        )
        if not match or not match.spec or set(spec.tools) - set(match.spec.tools):
            raise HTTPException(422, "工具必须属于已管理服务明确授权的范围")
    previous = {"revision": current.revision, "id": current.identifier} if current else None
    try:
        await gw.project(admin, spec, body, current, delete=retire)
        after = next((r for r in await gw.rows(admin, family) if r.name == name), None)
        if (after is None) != retire:
            raise HTTPException(502, "未确认下发结果")
    except HTTPException:
        await audit.append(
            session,
            actor,
            "gateway.uncertain",
            "gateway_operation",
            key,
            before=previous,
            note=change.note,
        )
        await session.commit()
        return ResourceResult(
            state="uncertain", text="未确认实际状态，请先刷新远端资源，检查失败记录后再操作"
        )
    await audit.append(
        session,
        actor,
        "gateway.retire" if retire else "gateway.publish",
        "gateway_config",
        key,
        before=previous,
        after={"id": after.identifier, "spec": spec.model_dump(), "revision": after.revision}
        if after
        else None,
        note=change.note,
    )
    await session.commit()
    if retire:
        return ResourceResult(state="retired", text="已撤下，网关列表已确认")
    return ResourceResult(state="published", text="已下发，网关已返回资源记录")


class GuardTest(BaseModel):
    name: str = Field(pattern=r"^gw_[a-zA-Z0-9_]{2,50}$")
    sample: str = Field(min_length=1, max_length=1000)
    direction: Literal["request", "response"] = "request"


@router.post("/guard-test")
async def guard_test(
    body: GuardTest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> dict[str, str]:
    from gw_contracts.litellm_admin import LiteLLMAdminError

    await access(request, session, principal, write=True)
    items = await gw.rows(admin, "guard")
    await _attach(session, items)
    if not any(r.name == body.name and r.managed and not r.drift for r in items):
        raise HTTPException(409, "请核对护栏归属和版本")
    try:
        response = await admin._call(
            "POST",
            "/guardrails/apply_guardrail",
            json={"guardrail_name": body.name, "text": body.sample, "input_type": body.direction},
        )
        verdict = "已改写" if response.get("response_text") != body.sample else "放行"
    except LiteLLMAdminError as exc:
        verdict = (
            "已拦截" if exc.status == 400 and "content blocked" in exc.body.lower() else "检查失败"
        )
    await audit.append(
        session,
        actor,
        "gateway.test",
        "gateway_operation",
        body.name,
        after={"verdict": verdict, "direction": body.direction},
    )
    await session.commit()
    return {"verdict": verdict}
