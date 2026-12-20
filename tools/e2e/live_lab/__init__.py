"""Opt-in extension for the single-user, loopback-only experience server."""

import asyncio
import logging
import re
import secrets
import subprocess
import uuid
from pathlib import Path
from time import time_ns

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response

from portal_api.api.deps import PrincipalDep, SessionDep, require
from portal_api.api.probe_routes import _access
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
from .store import Channel, Listing, Record, Route, Run, Store, configure, private, resolve

ADMIN = str(uuid.uuid5(uuid.NAMESPACE_URL, "e2e:staff:admin"))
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
        and employee.idp_subject == ADMIN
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
    if not binary.is_file() or not re.fullmatch(r"[\w-]{43}", private(root / "owner"), re.ASCII):
        raise ValueError("缺少本机 OpenCode 或通行证")
    lock = asyncio.Lock()

    async def local(request: Request, response: Response) -> None:
        request.state.lab_start = time_ns()
        response.headers["Cache-Control"] = "no-store"
        token = request.headers.get("X-Lab-Owner", "")
        host = f"localhost:{port}"
        if (
            not request.client
            or request.client.host != "127.0.0.1"
            or request.headers.get("host") != host
            or (request.method != "GET" and request.headers.get("origin") != "http://" + host)
            or not token.isascii()
            or not secrets.compare_digest(token, private(root / "owner"))
        ):
            raise HTTPException(403, "仅限本机持有人解锁")

    async def authorize(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
        if principal.subject != ADMIN or principal.realm != "staff":
            raise HTTPException(403, "请使用平台管理员账号")
        await _access(request, session, principal)
        await require(request, session, principal, None, "observability", "read")
        request.state.lab_auth = time_ns()

    router = APIRouter(
        prefix="/demo/internal",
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

    @router.get("")
    async def read(session: SessionDep) -> Record:
        return dict(
            config=store.state(),
            history=store.history(),
            busy=lock.locked(),
            ready=await active(session, app.state.live_identity),
        )

    @router.post("/configure")
    async def save(cmd: Channel | Listing | Route) -> Record:
        if lock.locked():
            raise HTTPException(409, "有请求正在执行，请稍后修改")
        state = store.state()
        configure(state, cmd)
        store.save(state)
        return state

    @router.post("/sync")
    async def retry() -> Record:
        if lock.locked():
            raise HTTPException(409, "有请求正在执行")
        async with lock:
            state = store.state()
            for row in store.history():
                if not row["link"]:
                    await sync(row)
                    store.save(state, row)
        return dict(history=store.history())

    @router.post("/run")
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
