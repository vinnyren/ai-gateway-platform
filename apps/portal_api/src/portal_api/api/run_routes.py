"""只返回运行摘要与允许的动作，不读取配置原文、客户请求内容或供应商凭证。"""

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from gw_contracts import valkey
from portal_api import restore_report, run_center, scaling
from portal_api.api import duty_routes, incident_routes
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require

router = APIRouter(prefix="/api/v1/operations")
router.include_router(incident_routes.router)
router.include_router(duty_routes.router)


class RetryRequest(BaseModel):
    run_id: int = Field(gt=0)
    note: str = Field(min_length=1, max_length=500, pattern=r"\S")


@router.get("/ledger-drill")
async def ledger_drill(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> restore_report.Readiness:
    await require(request, session, principal, None, "maintenance", "read")
    return await asyncio.to_thread(
        restore_report.read, request.app.state.settings.ledger_drill_file
    )


@router.get("/scaling")
async def scaling_status(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> scaling.ScalingView:
    await require(request, session, principal, None, "maintenance", "read")
    settings = request.app.state.settings
    if settings.env == "e2e" and getattr(request.app.state, "demo_scaling", None):
        return scaling.ScalingView.model_validate(request.app.state.demo_scaling)
    return await asyncio.to_thread(scaling.read, settings.scaling_file)


@router.get("/tasks")
async def task_overview(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[run_center.TaskStatus]:
    await require(request, session, principal, None, "maintenance", "read")
    rows = await run_center.overview(session, request.app.state.settings.internal_control_enabled)
    schedule = getattr(request.app.state, "local_schedule", None)
    if schedule is not None:
        for row in rows:
            row.local_schedule = schedule.get(row.task, "本机未调度" if row.minutes else "按需执行")
    return rows


@router.get("/tasks/{task}/history")
async def task_history(
    task: str,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[run_center.Run]:
    await require(request, session, principal, None, "maintenance", "read")
    if not run_center.visible(task, request.app.state.settings.internal_control_enabled):
        raise HTTPException(404, "任务不存在")
    rows = (
        await session.execute(
            text(
                "SELECT * FROM maintenance_history WHERE task=:task ORDER BY id DESC LIMIT :limit"
            ),
            {"task": task, "limit": limit},
        )
    ).mappings()
    return [run_center.Run.model_validate(row) for row in rows]


@router.post("/tasks/{task}/retry", status_code=202)
async def retry_task(
    task: str,
    body: RetryRequest,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> run_center.Retry:
    await require(request, session, principal, None, "maintenance", "read")
    await require(request, session, principal, None, "maintenance", "retry")
    retry = await run_center.request_retry(session, actor, task, body.run_id, body.note.strip())
    await session.commit()
    return retry


class ServiceStatus(BaseModel):
    name: str
    available: bool
    elapsed_ms: int


@router.get("/services")
async def services(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ServiceStatus]:
    """仅探测预先配置的服务。响应中不传递地址、异常文本或运行参数。"""
    await require(request, session, principal, None, "maintenance", "read")
    state = request.app.state

    async def ping() -> None:
        cache = valkey.connect(state.settings.valkey_url)
        try:
            await cache.ping()
        finally:
            await cache.aclose()

    async def probe(name: str, action: Callable[[], Awaitable[object]]) -> ServiceStatus:
        start = monotonic()
        try:
            async with asyncio.timeout(2):
                await action()
            ok = True
        except Exception:
            ok = False
        return ServiceStatus(
            name=name, available=ok, elapsed_ms=round((monotonic() - start) * 1000)
        )

    return list(
        await asyncio.gather(
            probe("PostgreSQL", lambda: session.scalar(text("SELECT 1"))),
            probe("Valkey", ping),
            probe("ClickHouse", lambda: state.clickhouse.command("SELECT 1")),
            probe("LiteLLM", lambda: state.litellm.liveliness()),
        )
    )
