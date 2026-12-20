"""Opt-in extension for the single-user, loopback-only experience server."""

import asyncio
import hashlib
import logging
import subprocess
import uuid
from pathlib import Path
from time import time_ns

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response

from portal_api import audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.models import (
    ApiToken,
    Department,
    DepartmentStatus,
    Employee,
    EmployeeStatus,
    TokenStatus,
)

from .client import execute
from .ledger import meter, project, span
from .store import Channel, Listing, Record, Route, Run, Store, configure, resolve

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


async def active(session: SessionDep, identity: Record) -> bool:
    dept = await session.get(Department, uuid.UUID(identity["principal_id"]))
    employee = await session.get(Employee, uuid.UUID(identity["employee_id"]))
    token = await session.get(ApiToken, uuid.UUID(identity["token_id"]))
    return bool(
        dept
        and dept.experiment_access
        and dept.status == DepartmentStatus.ACTIVE
        and employee
        and employee.department_id == dept.id
        and employee.status == EmployeeStatus.ACTIVE
        and token
        and token.status == TokenStatus.ACTIVE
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
    store = Store(root)
    binary = root / "node_modules/opencode-darwin-arm64/bin/opencode"
    if not binary.is_file():
        raise ValueError("缺少本机 OpenCode")
    lock = asyncio.Lock()

    async def local(request: Request, response: Response) -> None:
        request.state.lab_start = time_ns()
        response.headers["Cache-Control"] = "no-store"
        host = f"localhost:{port}"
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
        prefix="/api/v1/personal-plans",
        include_in_schema=False,
        dependencies=[Depends(local), Depends(authorize)],
    )

    async def sync(row: Record) -> None:
        try:
            row["link"] = await project(app, app.state.live_identity, row)
        except Exception as exc:
            LOG.warning("个人实测索引待同步 %s %s", row["id"], type(exc).__name__)
            row["link"] = ""

    async def restore() -> None:
        state = store.state()
        for row in store.history():
            await sync(row)
            store.save(state, row)

    app.state.restore_live = restore

    def history() -> list[Record]:
        return [
            dict(r, callRef=hashlib.sha256(("live-" + r["id"]).encode()).hexdigest()[:16])
            for r in store.history()
        ]

    @router.get("")
    async def read(session: SessionDep) -> Record:
        return dict(
            config=store.state(),
            history=history(),
            busy=lock.locked(),
            ready=await active(session, app.state.live_identity),
        )

    @router.post("/configure", dependencies=[Depends(manage)])
    async def save(cmd: Channel | Listing | Route, session: SessionDep, actor: ActorDep) -> Record:
        if lock.locked():
            raise HTTPException(409, "有请求正在执行，请稍后修改")
        async with lock:
            state = store.state()
            configure(state, cmd)
            await audit.append(
                session,
                actor,
                "personal_plan.configure",
                "personal_plan",
                cmd.target,
                after={"revision": state["revision"], "kind": type(cmd).__name__},
            )
            await session.commit()
            store.save(state)
            return state

    @router.post("/sync", dependencies=[Depends(manage)])
    async def retry() -> Record:
        if lock.locked():
            raise HTTPException(409, "有请求正在执行")
        async with lock:
            state = store.state()
            for row in store.history():
                if not row["link"]:
                    await sync(row)
                    store.save(state, row)
        return dict(history=history())

    @router.post("/run", dependencies=[Depends(invoke)])
    async def run(request: Request, cmd: Run, session: SessionDep) -> Record:
        if not await active(session, app.state.live_identity):
            raise HTTPException(409, "部门实验权限、员工或计量令牌未启用")
        if lock.locked():
            raise HTTPException(409, "仅限单人逐次调用，请等待本次完成")
        async with lock:
            state = store.state()
            row = resolve(state, cmd)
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
            store.begin(row, state["channels"][row["provider"]]["rpm"])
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
            with span(row, "meter"):
                meter(row)
            row["end"] = time_ns()
            if row["error"] == "version":
                state["models"][row["alias"]].update(checked=None, listed=False)
                state["revision"] += 1
            if cmd.action == "test" and not row["error"]:
                state["models"][row["alias"]]["checked"] = row["end"]
                state["revision"] += 1
            # Commit metering before publishing to the disposable analytics store.
            store.save(state, row)
            await sync(row)
            store.save(state, row)
            return dict(config=state, row=row, reply=reply)

    app.include_router(router)
