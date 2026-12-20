"""注册、邀请与充值的固定窗口计数和二次验证。拒绝也计数，业务回滚不重置窗口。"""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import audit, governance
from portal_api.models import AuditLog

Action = Literal["signup", "invite", "payment"]
RESOURCE = "behavior_policy"


class Controls(BaseModel):
    model_config = ConfigDict(extra="forbid")
    signup: int = Field(default=100, ge=1, le=10000)
    invite: int = Field(default=20, ge=1, le=10000)
    payment: int = Field(default=100, ge=1, le=10000)
    require_mfa: list[Action] = []
    human_check: list[Action] = []
    denied: list[str] = Field(default_factory=list, max_length=200)


class ControlChange(BaseModel):
    revision: int
    controls: Controls
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class Signal(BaseModel):
    code: str
    action: Action
    at: datetime
    count: int
    decision: str


class BehaviorBoard(BaseModel):
    revision: int
    controls: Controls
    signals: list[Signal]


async def read(session: AsyncSession) -> tuple[int, Controls]:
    latest = await governance.latest_event(session, RESOURCE, "active")
    return (latest.id, Controls.model_validate(latest.after)) if latest else (0, Controls())


async def board(session: AsyncSession) -> BehaviorBoard:
    revision, rules = await read(session)
    history = await session.scalars(
        select(AuditLog)
        .where(AuditLog.resource_type == "behavior_decision")
        .order_by(AuditLog.id.desc())
        .limit(50)
    )
    return BehaviorBoard(
        revision=revision,
        controls=rules,
        signals=[Signal.model_validate({**(e.after or {}), "at": e.occurred_at}) for e in history],
    )


async def save(session: AsyncSession, actor: audit.Actor, body: ControlChange) -> None:
    await governance.lock(session, RESOURCE)
    state = await board(session)
    if state.revision != body.revision:
        raise HTTPException(409, "风控配置已变更，请刷新")
    if set(body.controls.denied) - set(state.controls.denied) - {r.code for r in state.signals}:
        raise HTTPException(409, "只允许限制已核实的近期来源")
    await audit.append(
        session,
        actor,
        "behavior.change",
        RESOURCE,
        "active",
        before=state.controls.model_dump(),
        after=body.controls.model_dump(),
        note=body.reason,
    )
    await session.commit()


class Question(BaseModel):
    nonce: uuid.UUID | None = None
    prompt: str = ""


def _subject(actor: audit.Actor, action: Action) -> str:
    return hashlib.sha256(
        f"{actor.realm}|{actor.subject}|{action}|{actor.peer}".encode()
    ).hexdigest()


async def issue(db: AsyncSession, actor: audit.Actor, action: Action) -> Question:
    _, rules = await read(db)
    if action not in rules.human_check:
        return Question()
    a, b = secrets.randbelow(89) + 10, secrets.randbelow(9) + 1
    nonce = uuid.uuid4()
    await db.execute(text("DELETE FROM human_check WHERE expires_at <= now()"))
    await db.execute(
        text("""
        INSERT INTO human_check VALUES (:key,:nonce,:answer,now()+interval '2 minutes')
        ON CONFLICT(subject_key) DO UPDATE SET nonce=EXCLUDED.nonce,
        answer=EXCLUDED.answer, expires_at=EXCLUDED.expires_at"""),
        {"key": _subject(actor, action), "nonce": nonce, "answer": a + b},
    )
    await db.commit()
    return Question(nonce=nonce, prompt=f"{a} + {b}")


async def _consume(db: AsyncSession, request: Request, actor: audit.Actor, action: Action) -> bool:
    try:
        nonce = uuid.UUID(request.headers.get("X-Human-Check", ""))
    except ValueError:
        return False
    answer = await db.scalar(
        text("""
        DELETE FROM human_check WHERE subject_key=:key AND nonce=:nonce
        AND expires_at > now() RETURNING answer"""),
        {"key": _subject(actor, action), "nonce": nonce},
    )
    return answer is not None and request.headers.get("X-Human-Answer") == str(answer)


async def guard(request: Request, actor: audit.Actor, action: Action) -> None:
    basis = actor.peer if action == "signup" else actor.subject
    code = hashlib.sha256(f"{action}|{basis}".encode()).hexdigest()[:24]
    async with request.app.state.sessionmaker() as db, db.begin():
        _, rules = await read(db)
        bucket = int(datetime.now(UTC).timestamp()) // 600
        hits = await db.scalar(
            text("""
        INSERT INTO behavior_count(code,window_id,hits) VALUES (:code,:w,1)
        ON CONFLICT(code) DO UPDATE SET window_id=EXCLUDED.window_id,
        hits=CASE WHEN behavior_count.window_id=EXCLUDED.window_id THEN behavior_count.hits+1
              ELSE 1 END
        RETURNING hits"""),
            {"code": code, "w": bucket},
        )
        result = "允许"
        if code in rules.denied:
            result = "人工限制"
        elif hits > getattr(rules, action):
            result = "超过频率"
        elif action in rules.require_mfa and not actor.mfa:
            result = "需要多因素认证"
        elif action in rules.human_check and not await _consume(db, request, actor, action):
            result = "请重新完成人机核验，答案有误或题目已失效"
        if hits <= getattr(rules, action) + 1:
            await audit.append(
                db,
                actor,
                "behavior.check",
                "behavior_decision",
                code,
                after={"action": action, "decision": result, "count": hits, "code": code},
            )
    if result != "允许":
        raise HTTPException(429 if result == "超过频率" else 403, result)
