"""网关管理域。目录仅供检索，实际写操作有独立的权限和参数约束。"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from gw_domain.catalog import ComplianceLevel, ModelKind
from portal_api import audit, service_endpoints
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
    if not items:
        return
    ids = (
        select(func.max(AuditLog.id))
        .where(
            AuditLog.resource_type == "gateway_config",
            AuditLog.resource_id.in_([item.family + ":" + item.name for item in items]),
        )
        .group_by(AuditLog.resource_id)
    )
    stmt = select(AuditLog).where(AuditLog.id.in_(ids))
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
        targets=sorted(gw.references(await service_endpoints.configured(session, settings))),
        checks={},
        metrics={},
        tools=[],
        sample=settings.simulated_gateway,
    )

    if not out.sample:
        from gw_contracts.litellm_admin import LiteLLMAdminError
        from gw_domain.catalog import ComplianceLevel

        expected = set(
            await session.scalars(
                select(Channel.name).where(
                    Channel.status == ChannelStatus.ACTIVE,
                    Channel.personal_connection_id.is_(None),
                    Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
                )
            )
        )
        try:
            observed = {str(row["model_info"]["id"]) for row in await admin.list_deployments()}
            out.proxies = sorted(expected & observed)
            out.missing = sorted(expected - observed)
        except (LiteLLMAdminError, TypeError, KeyError, ValueError):
            pass

    observations: dict[str, dict[str, float]] = {}
    server_status: dict[str, str] = {}
    today = datetime.now(UTC).date()

    async def probe(group: str, path: str) -> None:
        try:
            if group in gw.ENDPOINTS:
                out.objects.extend(await gw.rows(admin, cast(gw.Family, group)))
            else:
                params = (
                    {
                        "start_date": (today - timedelta(days=6)).isoformat(),
                        "end_date": today.isoformat(),
                    }
                    if group in ("agent_usage", "guard_usage")
                    else {}
                )
                data = await gw.remote_call(admin, "GET", path, params=params)
                if group == "agent_usage":
                    for key in (
                        "total_spend",
                        "total_tokens",
                        "total_api_requests",
                        "total_failed_requests",
                    ):
                        v = data["metadata"].get(key)
                        if type(v) in (int, float):
                            out.metrics["agent_" + key] = v
                if group == "guard_usage":
                    for row in data.get("rows", []):
                        observations[row["name"]] = {
                            k: row[k]
                            for k in ("requestsEvaluated", "failRate", "avgLatency", "cost")
                            if type(row.get(k)) in (int, float)
                        }
                if group == "servers":
                    server_status.update(
                        {
                            r["server_id"]: str(r["status"])
                            for r in data
                            if r.get("status") in ("healthy", "unhealthy", "unknown")
                        }
                    )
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
                "agent_usage": "/agent/daily/activity/aggregated",
                "models": "/health/latest",
                "servers": "/v1/mcp/server/health",
                "tools": "/v1/mcp/tools",
            }.items()
        )
    )
    for item in out.objects:
        if item.family == "guard":
            item.counters = observations.get(item.name, {})
        if item.family == "mcp":
            item.status = server_status.get(item.identifier, "unknown")
    await _attach(session, out.objects)
    out.objects.sort(key=lambda item: (item.family, item.name))
    await audit.append(session, actor, "gateway.read", "gateway", "inventory")
    await session.commit()
    return out


class ResourceRevision(BaseModel):
    serial: int
    published: datetime
    digest: str
    spec: gw.ResourceSpec


@router.get("/resources/history/{family}/{name}")
async def resource_history(
    family: gw.Family, name: str, request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ResourceRevision]:
    """仅返回经过回读验证的门户表单，禁止回送代理原始参数和密钥。"""
    await access(request, session, principal)
    import re

    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{1,49}", name):
        raise HTTPException(422, "请核对资源名称")
    actual = ("/portal-proxy/" if family == "pass" else "gw_") + name
    records = await session.scalars(
        select(AuditLog)
        .where(
            AuditLog.resource_type == "gateway_config",
            AuditLog.resource_id == family + ":" + actual,
            AuditLog.action == "gateway.publish",
        )
        .order_by(AuditLog.id.desc())
        .limit(20)
    )
    result = []
    for record in records:
        after = record.after or {}
        if not after.get("revision") or not after.get("spec"):
            continue
        spec = gw.ResourceSpec.model_validate(after["spec"])
        if spec.family == family and spec.name == name:
            result.append(
                ResourceRevision(
                    serial=record.id,
                    published=record.occurred_at,
                    digest=str(after["revision"]),
                    spec=spec,
                )
            )
    return result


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
    if family in ("policy", "guard", "mcp", "toolset"):
        lock = "guard" if family in ("policy", "guard") else "mcp"
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "gw:dependencies:" + lock}
        )
    candidates = [r for r in await gw.rows(admin, family) if r.name == name]
    if len(candidates) > 1:
        raise HTTPException(409, "发现同名资源，无法确定唯一版本")
    current = candidates[0] if candidates else None
    if current:
        await _attach(session, [current])
        if not current.managed or change.revision != current.revision:
            raise HTTPException(409, "配置已变更或不由本平台管理，请刷新再操作")
    elif change.revision or retire:
        raise HTTPException(409, "远程资源已不存在，请刷新")
    if retire and current and family in ("guard", "mcp"):
        refs = await gw.rows(admin, "policy" if family == "guard" else "toolset")
        identifier = current.name if family == "guard" else current.identifier
        if any(identifier in r.references for r in refs):
            raise HTTPException(409, "仍有策略组或工具集引用此资源，请先迁移")
    if family == "policy" and not retire:
        if current:
            raise HTTPException(409, "请新建另一具名策略组，再迁移使用方")
        guards = await gw.rows(admin, "guard")
        await _attach(session, guards)
        if set(spec.guards) - {r.name for r in guards if r.managed and not r.drift}:
            raise HTTPException(422, "只能使用当前平台管理且回读一致的护栏")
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
    body = (
        {}
        if retire
        else gw.payload(
            spec,
            gw.references(await service_endpoints.configured(session, request.app.state.settings)),
        )
    )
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
        after = next((r for r in await gw.rows(admin, family, body) if r.name == name), None)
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
    verified = after is None or after._verified
    await audit.append(
        session,
        actor,
        "gateway.retire" if retire else "gateway.publish" if verified else "gateway.mismatch",
        "gateway_config",
        key,
        before=previous,
        after={
            "id": after.identifier,
            "spec": spec.model_dump(),
            "revision": after.revision if verified else "",
        }
        if after
        else None,
        note=change.note,
    )
    await session.commit()
    if not verified:
        return ResourceResult(state="uncertain", text="已登记但网关回读存在差异，请核对配置或撤下")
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


class ManagementStatus(BaseModel):
    service: str
    operations: list[str]
    state: Literal["ready", "unavailable", "unconfigured"]


@router.get("/management")
async def management_status(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> ManagementStatus:
    """只由部署端设置目标；探测调用不携带门户用户的认证信息。"""
    import os

    from portal_api import management_messages as pb

    await access(request, session, principal)
    service = pb.DESCRIPTOR.services_by_name["Management"]
    status = ManagementStatus(
        service=service.full_name,
        operations=[method.name for method in service.methods],
        state="unconfigured",
    )
    target = os.environ.get("PORTAL_GRPC_PROBE")
    if not target:
        return status
    import grpc

    if target.startswith(("127.0.0.1:", "[::1]:")):
        channel = grpc.aio.insecure_channel(target)
    else:
        channel = grpc.aio.secure_channel(target, grpc.ssl_channel_credentials())
    status.state = "unavailable"
    try:
        async with channel:
            ping = channel.unary_unary(
                f"/{status.service}/Check",
                request_serializer=pb.Empty.SerializeToString,
                response_deserializer=pb.Status.FromString,
            )
            response = await ping(pb.Empty(), timeout=1.5)
            if response.version == status.service:
                status.state = "ready"
    except grpc.RpcError:
        pass
    return status


@router.get("/management/schema", response_class=Response)
async def management_schema(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> Response:
    from importlib.resources import files

    await access(request, session, principal)
    return Response(
        files("portal_api").joinpath("management.proto").read_bytes(),
        media_type="text/plain",
        headers={"Content-Disposition": 'attachment; filename="management.proto"'},
    )


@router.get("/management/openapi", response_class=Response)
async def management_openapi(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
) -> Response:
    from fastapi.responses import JSONResponse

    await access(request, session, principal)
    return JSONResponse(
        request.app.openapi(),
        headers={"Content-Disposition": 'attachment; filename="portal-openapi.json"'},
    )
