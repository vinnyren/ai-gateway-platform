"""Employee Playground bindings and local programming transport."""

import asyncio
import logging
import re
import uuid
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from time import time_ns

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from gw_domain.network import allowed
from portal_api import audit
from portal_api.api.catalog_routes import save_listing
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.api.routes import issue_token, revoke_token
from portal_api.api.schemas import ModelListingIn, TokenIn
from portal_api.internal_models import InternalModels, scope_for
from portal_api.models import (
    ApiToken,
    Department,
    DepartmentStatus,
    Employee,
    EmployeeStatus,
    Project,
    TokenStatus,
)

from .client import execute
from .ledger import project, span
from .store import Record, Run, history, insert, resolve, save

LOG = logging.getLogger(__name__)


class ScopeInput(BaseModel, extra="forbid"):
    project_id: uuid.UUID
    models: list[str] = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=80)


async def identity_for(session: SessionDep, subject: str) -> Record:
    key = await session.scalar(
        text("SELECT token_id FROM playground_scope WHERE subject=:subject"), {"subject": subject}
    )
    if not key:
        return {}
    row = await session.get(ApiToken, key)
    if not row or not row.employee_id or not row.department_id or not row.project_id:
        return {}
    return dict(
        token_id=str(row.id),
        employee_id=str(row.employee_id),
        principal_id=str(row.department_id),
        project_id=str(row.project_id),
    )


async def scope_required(request: Request, session: SessionDep) -> InternalModels:
    scope = await scope_for(request, session)
    if not scope:
        raise HTTPException(403, "未启用内部范围")
    return scope


async def active(
    session: SessionDep, identity: Record, subject: str, models: set[str] | None = None
) -> bool:
    if not identity:
        return False
    dept = await session.get(Department, uuid.UUID(identity["principal_id"]))
    employee = await session.get(Employee, uuid.UUID(identity["employee_id"]))
    token = await session.get(ApiToken, uuid.UUID(identity["token_id"]))
    project_row = await session.get(Project, uuid.UUID(identity["project_id"]))
    return bool(
        dept
        and dept.experiment_access
        and not dept.budget_suspended
        and dept.status == DepartmentStatus.ACTIVE
        and employee
        and employee.department_id == dept.id
        and employee.status == EmployeeStatus.ACTIVE
        and employee.idp_subject == subject
        and project_row
        and project_row.department_id == dept.id
        and token
        and token.status == TokenStatus.ACTIVE
        and token.environment == "test"
        and token.revoked_at is None
        and (token.expires_at is None or token.expires_at > datetime.now(UTC))
        and token.customer_org_id is None
        and token.models
        and (models or set()) <= set(token.models)
        and token.allowed_cidrs
        and allowed(ip_address("127.0.0.1"), token.allowed_cidrs)
        and token.employee_id == employee.id
        and token.department_id == dept.id
        and str(token.project_id) == identity["project_id"]
    )


def mount(app: FastAPI, command: str, origin: str) -> None:
    binary = Path(command)
    if (
        not binary.is_absolute()
        or not binary.is_file()
        or not re.fullmatch(r"http://localhost:[0-9]{1,5}", origin)
    ):
        raise ValueError("请配置本机 OpenCode 可执行路径和管理后台回环地址")
    lock = asyncio.Lock()
    app.state.personal_lock = lock
    host = origin.removeprefix("http://")

    async def local(request: Request, response: Response) -> None:
        request.state.lab_start = time_ns()
        response.headers["Cache-Control"] = "no-store"
        if (
            not request.client
            or request.client.host != "127.0.0.1"
            or request.headers.get("host") != host
            or (request.method != "GET" and request.headers.get("origin") != "http://" + host)
            or request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")
        ):
            raise HTTPException(403, "仅限本机工作台")

    async def authorize(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
        if principal.realm != "staff":
            raise HTTPException(403, "仅限内部员工")
        await require(request, session, principal, None, "personal_plan", "read")
        request.state.lab_auth = time_ns()

    async def manage(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
        await require(request, session, principal, None, "personal_plan", "manage")

    async def invoke(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
        await require(request, session, principal, None, "personal_plan", "invoke")

    router = APIRouter(
        prefix="/api/v1",
        include_in_schema=False,
        dependencies=[Depends(local), Depends(authorize)],
    )

    async def sync(row: Record, *, measure: bool = False) -> None:
        try:
            row["link"] = await project(app, row["identity"], row, measure=measure)
        except Exception as exc:
            LOG.warning("内部回执待同步 %s %s", row["id"], type(exc).__name__)
            row["link"] = ""
        async with app.state.sessionmaker.begin() as db:
            await save(db, row)

    def receipt(row: Record) -> Record:
        return {k: v for k, v in row.items() if k != "identity"}

    @router.get("/personal-plans")
    async def read(request: Request, session: SessionDep, principal: PrincipalDep) -> Record:
        scope = await scope_required(request, session)
        identity = await identity_for(session, principal.subject)
        member = await session.scalar(
            select(Employee).where(Employee.idp_subject == principal.subject)
        )
        dept = await session.get(Department, member.department_id) if member else None
        projects = (
            list(
                await session.scalars(
                    select(Project).where(Project.department_id == dept.id).order_by(Project.name)
                )
            )
            if dept
            else []
        )
        token = await session.get(ApiToken, uuid.UUID(identity["token_id"])) if identity else None
        config = await scope.config(session)
        config["connections"] = [
            dict(
                id=str(c.id),
                name=c.name,
                endpoint=c.base_url,
                expires=c.expires_at,
                revision=c.revision,
                mine=c.personal_owner == principal.subject,
            )
            for c in scope.connections.values()
        ]
        for alias, channel in config["channels"].items():
            channel["mine"] = scope.connection(alias).personal_owner == principal.subject
        return dict(
            config=config,
            history=[receipt(row) for row in await history(session)],
            busy=lock.locked(),
            ready=await active(session, identity, principal.subject),
            scope=dict(
                department=str(dept.id) if dept else "",
                name=dept.name if dept else "",
                experiment=bool(dept and dept.experiment_access),
                employee=member.display_name if member else "",
                projects=[dict(id=str(x.id), name=x.name) for x in projects],
                project=next((x.name for x in projects if token and x.id == token.project_id), ""),
                token=token.alias if token else "",
                models=token.models if token else [],
                environment=token.environment if token else None,
            ),
        )

    @router.put("/personal-plans/scope", dependencies=[Depends(manage), Depends(invoke)])
    async def bind(
        body: ScopeInput,
        request: Request,
        response: Response,
        session: SessionDep,
        principal: PrincipalDep,
        actor: ActorDep,
        litellm: LiteLLMDep,
    ) -> Record:
        scope = await scope_required(request, session)
        employee = await session.scalar(
            select(Employee).where(Employee.idp_subject == principal.subject)
        )
        if not employee or employee.status != EmployeeStatus.ACTIVE:
            raise HTTPException(403, "请先将本人添加为部门员工")
        project_row = await session.get(Project, body.project_id)
        if not project_row or project_row.department_id != employee.department_id:
            raise HTTPException(403, "请使用本人所属部门的项目")
        if not set(body.models) <= scope.models:
            raise HTTPException(422, "只能授权已添加的内部模型")
        for model in body.models:
            scope.check_owner(model[4:], principal.subject)
        if lock.locked():
            raise HTTPException(409, "请等待当前调用结束")
        async with lock:
            prior = await identity_for(session, principal.subject)
            if prior:
                if prior["employee_id"] != str(employee.id):
                    raise HTTPException(403, "绑定员工已变更，请先核对原令牌")
                await require(
                    request, session, principal, employee.department_id, "token", "revoke_own"
                )
            issued = await issue_token(
                employee.department_id,
                TokenIn(
                    employee_id=employee.id,
                    project_id=body.project_id,
                    alias=body.name,
                    environment="test",
                    models=body.models,
                    allowed_cidrs=["127.0.0.1/32"],
                ),
                response,
                request,
                session,
                principal,
                actor,
                litellm,
            )
            await session.execute(
                text("""INSERT INTO playground_scope(subject,token_id) VALUES(:subject,:token)
                ON CONFLICT(subject) DO UPDATE SET token_id=excluded.token_id"""),
                dict(subject=principal.subject, token=issued.id),
            )
            await audit.append(
                session,
                actor,
                "playground.scope",
                "api_token",
                str(issued.id),
                after=dict(models=body.models, project=str(body.project_id)),
            )
            if prior:
                # Only revoke the previously bound, server-issued Playground token.
                await revoke_token(
                    uuid.UUID(prior["token_id"]), request, session, principal, actor, litellm
                )
            await session.commit()
        return {"bound": True}

    @router.post("/personal-plans/sync", dependencies=[Depends(manage)])
    async def retry(session: SessionDep) -> Record:
        if lock.locked():
            raise HTTPException(409, "有请求正在执行")
        async with lock:
            for row in await history(session):
                if not row["link"] and row.get("end") and row.get("identity"):
                    await sync(row)
        return {"synced": True}

    @router.post("/personal-plans/run", dependencies=[Depends(invoke)])
    async def run(
        request: Request, cmd: Run, session: SessionDep, principal: PrincipalDep, actor: ActorDep
    ) -> Record:
        identity = await identity_for(session, principal.subject)
        if lock.locked():
            raise HTTPException(409, "仅限本人逐次调用，请等待本次完成")
        async with lock:
            await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('portal.routing'))"))
            scope = await scope_required(request, session)
            row = await resolve(scope, session, cmd)
            scope.check_owner(row["alias"], principal.subject)
            row["identity"] = identity
            needed = {"exp/" + row["alias"]}
            if cmd.action == "play":
                needed.add(cmd.target)
            if not await active(session, identity, principal.subject, needed):
                raise HTTPException(403, "仅限已授权本人，且部门、项目、测试令牌及模型范围有效")
            row.update(
                start=request.state.lab_start,
                steps=[
                    dict(
                        name="auth",
                        parent="root",
                        start=request.state.lab_start,
                        end=request.state.lab_auth,
                        failed=False,
                    ),
                    dict(
                        name="route",
                        parent="root",
                        start=request.state.lab_auth,
                        end=time_ns(),
                        failed=False,
                    ),
                ],
            )
            box = app.state.channel_box
            key = box.open(scope.connection(row["alias"])) if box else None
            if not key:
                raise HTTPException(409, "请先在渠道管理配置连接凭据")
            await insert(session, identity["token_id"], row, rpm=row["rpm"])
            await audit.append(
                session,
                actor,
                "internal.invoke",
                "channel",
                row["channelId"],
                after={
                    "request": cmd.id,
                    "route": row["route"],
                    "price_version": row["priceVersion"],
                },
            )
            await session.commit()
            reply = ""
            with span(row, "client"):
                try:
                    reply = await asyncio.to_thread(execute, binary, key, cmd.prompt, row)
                except Exception as exc:
                    LOG.warning("个人实测未完成 %s %s", cmd.id, type(exc).__name__)
                    row["error"] = row["error"] or "client"
            # The event timestamp is fixed before writing. The metering span
            # continues through worker settlement and ClickHouse readback.
            row["end"] = row["meteredAt"] = time_ns()
            row["steps"].append(
                dict(name="meter", parent="root", start=row["end"], end=row["end"], failed=True)
            )
            await save(session, row)
            await session.commit()
            await sync(row, measure=True)
            if row["error"] == "version":
                body = ModelListingIn(
                    display_name=row["model"],
                    vendor=row["provider"],
                    hidden=True,
                    capabilities=["chat"],
                )
                model = "exp/" + row["alias"]
                await scope.write_release(
                    session, actor, model, body, row["limit"], row["priceVersion"]
                )
                await save_listing(session, actor, model, body)
            await save(session, row)
            await session.commit()
            return dict(config=await scope.config(session), row=receipt(row), reply=reply)

    app.include_router(router)
