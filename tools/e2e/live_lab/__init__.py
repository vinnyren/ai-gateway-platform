"""Opt-in extension for the single-user, loopback-only experience server."""

import asyncio
import logging
import subprocess
import uuid
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from time import time_ns

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from sqlalchemy import text

from gw_domain.network import allowed
from portal_api import audit
from portal_api.api.catalog_routes import save_listing
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.api.schemas import ModelListingIn
from portal_api.internal_models import InternalModels
from portal_api.models import (
    ApiToken,
    Department,
    DepartmentStatus,
    Employee,
    EmployeeStatus,
    Project,
    TokenStatus,
)
from portal_api.probes.receipts import PLANS
from tools.model_probe.bridge import ENDPOINTS

from .bootstrap import check_root, checkpoint
from .client import execute
from .ledger import project, span
from .store import Record, Run, history, insert, resolve, save

LOG = logging.getLogger(__name__)


def credential(provider: str) -> str:
    if provider not in ("ARK", "QF"):
        raise ValueError("unknown plan")
    result = subprocess.run(
        [
            "/usr/bin/security",
            "find-generic-password",
            "-s",
            "cn.shuheng.local.personal.8890",
            "-a",
            provider,
            "-w",
        ],
        capture_output=True,
        timeout=8,
        check=True,
    )
    value = result.stdout.decode().strip()
    if not value:
        raise ValueError("missing plan")
    return value


async def active(
    session: SessionDep, identity: Record, subject: str, models: set[str] | None = None
) -> bool:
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


def mount_live(app: FastAPI, root: Path, port: int) -> None:
    if (
        port != 8890
        or app.state.settings.env != "e2e"
        or not app.state.settings.internal_control_enabled
    ):
        raise ValueError("仅供本机内部演示环境")
    check_root(root)
    binary = root / "node_modules/opencode-darwin-arm64/bin/opencode"
    if not binary.is_file():
        raise ValueError("缺少本机 OpenCode")
    scope = InternalModels(
        PLANS,
        {k: v.removesuffix("/chat/completions") for k, v in ENDPOINTS.items()},
        host=f"localhost:{port}",
    )
    app.state.live_root = root
    app.state.plan_adapter = scope
    lock = scope.lock

    async def local(request: Request, response: Response) -> None:
        request.state.lab_start = time_ns()
        response.headers["Cache-Control"] = "no-store"
        host = scope.host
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
            row["link"] = await project(app, app.state.live_identity, row, measure=measure)
        except Exception as exc:
            LOG.warning("内部回执待同步 %s %s", row["id"], type(exc).__name__)
            row["link"] = ""
        async with app.state.sessionmaker.begin() as db:
            await save(db, row)

    app.state.sync_receipt = sync

    @router.get("/personal-plans")
    async def read(session: SessionDep, principal: PrincipalDep) -> Record:
        identity = app.state.live_identity
        dept = await session.get(Department, uuid.UUID(identity["principal_id"]))
        project_row = await session.get(Project, uuid.UUID(identity["project_id"]))
        member = await session.get(Employee, uuid.UUID(identity["employee_id"]))
        token = await session.get(ApiToken, uuid.UUID(identity["token_id"]))
        return dict(
            config=await scope.config(session),
            history=await history(session, identity["token_id"]),
            busy=lock.locked(),
            ready=await active(session, identity, principal.subject),
            scope=dict(
                department=identity["principal_id"],
                name=dept.name if dept else "",
                project=project_row.name if project_row else "",
                employee=member.display_name if member else "",
                token=token.alias if token else "",
                models=token.models if token else [],
                environment=token.environment if token else None,
            ),
        )

    @router.post("/personal-plans/sync", dependencies=[Depends(manage)])
    async def retry(session: SessionDep) -> Record:
        if lock.locked():
            raise HTTPException(409, "有请求正在执行")
        async with lock:
            for row in await history(session, app.state.live_identity["token_id"]):
                if not row["link"] and row.get("end"):
                    await sync(row)
        return {"synced": True}

    @router.post("/personal-plans/run", dependencies=[Depends(invoke)])
    async def run(
        request: Request, cmd: Run, session: SessionDep, principal: PrincipalDep, actor: ActorDep
    ) -> Record:
        identity = app.state.live_identity
        if lock.locked():
            raise HTTPException(409, "仅限本人逐次调用，请等待本次完成")
        async with lock:
            await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('portal.routing'))"))
            row = await resolve(scope, session, cmd)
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
                    row["error"] = "credential"
                    key = await asyncio.to_thread(credential, row["provider"])
                    row["error"] = ""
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
            await checkpoint(app)
            return dict(config=await scope.config(session), row=row, reply=reply)

    app.include_router(router)
