"""Internal validation with local capabilities. No personal credential, URL or prompt fields."""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from portal_api import audit
from portal_api.api.deps import ActorDep, SessionDep
from portal_api.api.offline_lab_routes import _access
from portal_api.models import AuditLog

router = APIRouter(prefix="/api/v1/operations/local-lab", dependencies=[Depends(_access)])
RESOURCE = "private_node_exercise"
LATEST = select(AuditLog).where(AuditLog.resource_type == RESOURCE).order_by(AuditLog.id.desc())
Node = Literal["a", "b"]


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    action: Literal[
        "new",
        "verify",
        "approve",
        "run",
        "stop",
        "start",
        "invalidate",
        "retire",
        "renew",
        "switch",
    ]
    node: Node = "a"
    allowance: int = Field(default=5, ge=1, le=50)
    cooldown: int = Field(default=30, ge=5, le=3600)
    session: Literal[1, 2] = 1


class Observation(BaseModel):
    available: bool = False
    live: list[Node] = Field(default_factory=list)
    valid: bool = False
    ok: bool = False
    model: str = ""
    tokens: int = 0
    ms: int = 0


class Exercise(BaseModel):
    marker: str = ""
    node: Node = "a"
    allowance: int = 5
    cooldown: int = 30
    spent: int = 0
    total: int = 0
    tokens: int = 0
    model: str = ""
    verified_until: datetime | None = None
    resume_at: datetime | None = None
    expires: datetime | None = None
    phase: Literal["empty", "pending", "review", "active", "cooling", "blocked", "retired"] = (
        "empty"
    )
    checks: list[bool] = Field(default_factory=list)
    first: int = 0
    second: int = 0
    note: str = ""
    passed: bool = False


class JournalItem(BaseModel):
    at: datetime
    marker: str
    note: str
    passed: bool
    revision: int


class ExportState(BaseModel):
    revision: int = 0
    step: Literal["request", "review", "waiting", "download"] = "request"
    deadline: datetime | None = None


class ExportChange(BaseModel, extra="forbid"):
    action: Literal["request", "approve", "reject", "download"]
    snapshot: int = Field(gt=0)
    revision: int = Field(ge=0)


class ExportResult(BaseModel):
    rows: list[JournalItem]
    marker: str


EXPORT = "private_exercise_export"


async def export_state(session: SessionDep, marker: str, actor: ActorDep) -> ExportState:
    if not marker:
        return ExportState()
    row = await session.scalar(
        select(AuditLog)
        .where(AuditLog.resource_type == EXPORT, AuditLog.resource_id == marker)
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    if not row:
        return ExportState()
    deadline = row.occurred_at + timedelta(minutes=10)
    if row.action not in (
        "local_export.request",
        "local_export.approve",
    ) or deadline <= datetime.now(UTC):
        return ExportState(revision=row.id)
    own = (row.after or {}).get("owner") == actor.subject
    state = ExportState(revision=row.id, deadline=deadline, step="waiting")
    if row.action == "local_export.request" and not own:
        state.step = "review"
    elif row.action == "local_export.approve" and own:
        state.step = "download"
    return state


class Board(BaseModel):
    export: ExportState
    revision: int
    state: Exercise
    probe: Observation
    can_review: bool
    records: list[JournalItem]


def endpoint(request: Request) -> str:
    cfg = request.app.state.settings
    return str(cfg.local_lab_socket) if cfg.env == "e2e" else ""


async def invoke(
    socket: str, s: Exercise, op: str, slot: int = 1, request_id: str = ""
) -> Observation:
    if not socket:
        return Observation()
    async with httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(uds=socket),
        trust_env=False,
        base_url="http://local",
        timeout=22,
    ) as client:
        try:
            response = await client.post(
                "/action",
                json=dict(
                    marker=s.marker, node=s.node, action=op, slot=slot, request_id=request_id
                ),
            )
            response.raise_for_status()
            return Observation.model_validate(response.json())
        except (ValueError, httpx.HTTPError):
            return Observation()


@router.get("")
async def board(request: Request, session: SessionDep, actor: ActorDep) -> Board:
    rows = list(await session.scalars(LATEST.limit(30)))
    state = Exercise()
    records = []
    for i, row in enumerate(rows):
        data = row.after or {}
        item = Exercise.model_validate(data["state"])
        if i == 0:
            state = item
        records.append(
            JournalItem(
                at=row.occurred_at,
                marker=item.marker,
                note=item.note,
                passed=item.passed,
                revision=row.id,
            )
        )
    mine = bool(rows and (rows[0].after or {}).get("applicant") == actor.subject)
    observation = await invoke(endpoint(request), state, "status")
    return Board(
        revision=rows[0].id if rows else 0,
        state=state,
        records=records,
        export=await export_state(session, state.marker, actor),
        can_review=not mine and state.phase == "review",
        probe=observation,
    )


async def apply(
    socket: str, prev: Exercise, change: Operation, now: datetime, applicant: str, actor: str
) -> tuple[Exercise, str]:
    s = prev.model_copy(deep=True)
    op = change.action

    def done(note: str, passed: bool = True) -> tuple[Exercise, str]:
        s.note = note
        s.passed = passed
        return s, applicant

    async def send(action: str) -> Observation:
        return await invoke(
            socket,
            s,
            action,
            change.session,
            f"{s.marker}/{change.revision}/{action}/{change.session}",
        )

    if op == "new":
        if s.phase not in ("empty", "retired"):
            raise HTTPException(409, "先退役当前批次")
        s = Exercise(
            marker="LAB-" + uuid4().hex[:12],
            allowance=change.allowance,
            cooldown=change.cooldown,
            node=change.node,
            phase="pending",
            expires=now + timedelta(hours=1),
        )
        result = await send("new")
        if not result.available or not result.valid:
            raise HTTPException(503, "本机实验节点或模型未接入")
        applicant = actor
        return done("已签发两份本机短期凭据，待核验")
    if s.phase in ("empty", "retired"):
        return done("没有可用批次，拒绝操作", False)
    if op == "retire":
        result = await send("retire")
        if not result.available or result.valid:
            raise HTTPException(503, "尚未确认凭据已回收")
        s.phase = "retired"
        return done(f"凭据已回收，废止余量 {s.allowance - s.spent} 次")
    if s.phase == "blocked":
        return done("风险隔离中，只允许退役", False)
    if op == "invalidate":
        result = await send("invalidate")
        if not result.available or result.valid:
            raise HTTPException(503, "停用未获确认")
        s.phase = "blocked"
        return done("停用两份凭据，当前批次已隔离")
    if not s.expires or now >= s.expires:
        s.phase = "blocked"
        return done("短期凭据已到期，须退役", False)
    if s.phase == "cooling":
        if op != "renew" or not s.resume_at or now < s.resume_at:
            return done("额度耗尽，冷却结束后须重新核验和复核", False)
        s.spent = 0
        s.phase = "pending"
        s.resume_at = None
        s.checks = []
        s.verified_until = None
        applicant = actor
        return done("冷却已结束，等待重新核验")
    if op == "renew":
        raise HTTPException(409, "当前批次未进入冷却")
    if op in ("start", "stop", "switch"):
        if op == "switch":
            s.node = "b" if s.node == "a" else "a"
        else:
            result = await send(op)
            if not result.available or (s.node in result.live) != (op == "start"):
                raise HTTPException(503, "节点状态未确认")
        s.phase = "pending"
        s.checks = []
        s.verified_until = None
        applicant = actor
        return done(
            {"start": "监听已恢复", "stop": "监听已停止", "switch": "已变更绑定"}[op]
            + "，需要重新核验与复核"
        )
    if op == "verify":
        result = await send("verify")
        s.checks = [
            result.available,
            result.valid,
            s.node in result.live,
            result.ok,
            bool(result.model),
            s.spent < s.allowance,
        ]
        s.phase = "review" if all(s.checks) else ("pending" if result.valid else "blocked")
        s.verified_until = now + timedelta(minutes=10) if s.phase == "review" else None
        s.model = result.model
        if not all(s.checks):
            return done("核验未通过，停止调用", False)
        return done(f"节点 {s.node.upper()} 六项通过 · {result.ms} ms，等待另一人复核")
    if not s.verified_until or now >= s.verified_until:
        s.phase = "pending"
        return done("没有有效核验记录，请重新核验", False)
    if op == "approve":
        if actor == applicant:
            raise HTTPException(403, "申请人不能自行复核")
        if s.phase != "review":
            raise HTTPException(409, "没有待复核的核验结果")
        current = await send("status")
        if not current.valid or s.node not in current.live:
            s.phase = "pending"
            return done("节点或授权已变化，重新核验", False)
        s.phase = "active"
        return done("独立复核通过，可执行固定推理")
    if s.phase != "active" or s.spent >= s.allowance:
        return done("未通过复核或配额不足，拒绝调用", False)
    call = await send("run")
    if not call.ok or call.model != s.model or call.tokens <= 0:
        s.phase = "blocked"
        return done("回执异常，已隔离本批次。请核查后退役", False)
    s.spent += 1
    s.total += 1
    s.tokens += call.tokens
    if change.session == 1:
        s.first += 1
    else:
        s.second += 1
    if s.spent >= s.allowance:
        s.phase = "cooling"
        s.resume_at = now + timedelta(seconds=s.cooldown)
    return done(
        f"会话 {change.session} · 槽位 {change.session} · 节点 {s.node.upper()}"
        f" · {call.tokens} Token · {call.ms} ms"
    )


@router.post("")
async def perform(
    request: Request, session: SessionDep, actor: ActorDep, change: Operation
) -> Board:
    socket = endpoint(request)
    if not socket:
        raise HTTPException(404, "未启用本机实验")
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('portal.private_node_exercise'))")
    )
    row = await session.scalar(LATEST.limit(1))
    if (row.id if row else 0) != change.revision:
        raise HTTPException(409, "实验状态已变化，请刷新")
    data = (row.after or {}) if row else {}
    before = Exercise.model_validate(data.get("state", {}))
    result, owner = await apply(
        socket, before, change, datetime.now(UTC), str(data.get("applicant", "")), actor.subject
    )
    await audit.append(
        session,
        actor,
        "local_lab." + change.action,
        RESOURCE,
        result.marker or "none",
        before={"revision": change.revision},
        after={"state": result.model_dump(mode="json"), "applicant": owner},
        note=result.note,
    )
    await session.commit()
    return await board(request, session, actor)


@router.post("/export")
async def export_exercise(
    request: Request, session: SessionDep, actor: ActorDep, body: ExportChange
) -> ExportResult:
    if not endpoint(request):
        raise HTTPException(404, "未启用本机实验")
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('portal.private_node_exercise'))")
    )
    current = await board(request, session, actor)
    marker = current.state.marker
    if (
        current.revision != body.snapshot
        or current.export.revision != body.revision
        or current.state.phase != "retired"
    ):
        raise HTTPException(409, "批次未退役或操作已过期")
    expected = "review" if body.action in ("approve", "reject") else body.action
    if current.export.step != expected:
        raise HTTPException(403, "请核对申请人、复核人和授权时效")
    owner = actor.subject
    if body.action in ("approve", "reject"):
        prior = await session.get(AuditLog, body.revision)
        if not prior or prior.actor == actor.subject:
            raise HTTPException(403, "不能自行复核导出")
        owner = prior.actor
    rows = [r for r in current.records if r.marker == marker] if body.action == "download" else []
    await audit.append(
        session,
        actor,
        "local_export." + body.action,
        EXPORT,
        marker,
        after={"owner": owner, "snapshot": body.snapshot, "delivered": len(rows)},
    )
    await session.commit()
    return ExportResult(rows=rows, marker=marker)
