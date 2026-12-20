"""按渠道维护当月题集。版本随已批准的题面变化，旧证据不得复用。"""

from dataclasses import replace
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.plans import BILLING_TZ
from portal_api import audit
from portal_api.api.deps import ActorDep, LiteLLMDep, SessionDep
from portal_api.probes.banks import Question, dataset_name, questions

router = APIRouter(prefix="/{channel_id}/items")


class BankEdit(BaseModel, extra="forbid", str_strip_whitespace=True):
    item: str = Field(pattern=r"^[FSC][0-9]{3}$")
    dataset: str = Field(max_length=80)
    prompt: str = Field(default="", max_length=500)
    a: int = Field(default=12, ge=1, le=999)
    b: int = Field(default=20, ge=1, le=999)
    note: str = Field(min_length=1, max_length=200)


class BankReview(BaseModel, extra="forbid", str_strip_whitespace=True):
    approve: bool
    note: str = Field(min_length=1, max_length=200)


class BankEntry(BaseModel):
    key: str
    prompt: str
    difficulty: str | None


class BankRevision(BaseModel):
    id: int
    item: str
    prompt: str
    expected: int | None
    phase: str
    author: str
    reviewer: str | None
    final_reviewer: str | None
    created_at: datetime


class BankBoard(BaseModel):
    dataset: str
    items: list[BankEntry]
    history: list[BankRevision]


def month() -> str:
    return datetime.now(BILLING_TZ).strftime("%Y-%m")


async def snapshot(session: AsyncSession, key: UUID, period: str) -> tuple[str, list[Question]]:
    rows = await session.execute(
        text("""
        SELECT DISTINCT ON (item) item,prompt,expected FROM probe_edit
        WHERE channel_id=:key AND month=:month AND phase='approved' ORDER BY item,id DESC
    """),
        {"key": key, "month": period},
    )
    edits = {row.item: row for row in rows}
    items = [
        replace(q, prompt=edits[q.key].prompt, expected=edits[q.key].expected)
        if q.key in edits
        else q
        for q in questions(period)
    ]
    return dataset_name(period, items), items


def edited(body: BankEdit, q: Question) -> tuple[str, int | None]:
    if q.bank == "C":
        a, b = body.a, body.b
        if q.difficulty == "hard":
            return f"仅输出整数。取 ({a} × {a} + {b}) 除以 97 的非负余数", (a * a + b) % 97
        if q.difficulty == "medium":
            return f"仅输出整数。{a} × {b} - 9", a * b - 9
        return f"仅输出整数。{a} + {b}", a + b
    if len(body.prompt) < 3 or body.prompt == q.prompt:
        raise HTTPException(422, "请修改题面，至少三个字")
    return body.prompt, None


@router.get("")
async def items(channel_id: UUID, session: SessionDep) -> BankBoard:
    from portal_api.probes.service import target

    await target(session, channel_id)
    period = month()
    dataset, rows = await snapshot(session, channel_id, period)
    edits = await session.execute(
        text("""
        SELECT * FROM probe_edit WHERE channel_id=:key AND month=:month
        ORDER BY phase IN ('review','final') DESC,id DESC LIMIT 100
    """),
        {"key": channel_id, "month": period},
    )
    return BankBoard(
        dataset=dataset,
        items=[BankEntry(key=q.key, prompt=q.prompt, difficulty=q.difficulty) for q in rows],
        history=[BankRevision.model_validate(row) for row in edits.mappings()],
    )


@router.post("")
async def propose(channel_id: UUID, body: BankEdit, session: SessionDep, actor: ActorDep) -> int:
    from portal_api.probes.service import target

    await target(session, channel_id, lock=True)
    period = month()
    dataset, rows = await snapshot(session, channel_id, period)
    q = next((item for item in rows if item.key == body.item), None)
    if dataset != body.dataset or q is None:
        raise HTTPException(409, "题集已变化，请刷新")
    prompt, expected = edited(body, q)
    key = await session.scalar(
        text("""
        INSERT INTO probe_edit(channel_id,month,item,prompt,expected,phase,author)
        VALUES(:key,:month,:item,:prompt,:expected,'review',:actor)
        ON CONFLICT DO NOTHING RETURNING id
    """),
        {
            "key": channel_id,
            "month": period,
            "item": body.item,
            "prompt": prompt,
            "expected": expected,
            "actor": actor.subject,
        },
    )
    if key is None:
        raise HTTPException(409, "当前题目已有待审修改")
    await audit.append(
        session,
        actor,
        "bank.submit",
        "probe_edit",
        str(key),
        after={"channel": channel_id, "item": body.item},
        note=body.note,
    )
    await session.commit()
    return int(key)


@router.post("/{edit_id}/review")
async def judge(
    channel_id: UUID,
    edit_id: int,
    body: BankReview,
    session: SessionDep,
    actor: ActorDep,
    request: Request,
    admin: LiteLLMDep,
) -> str:
    from portal_api.probes.service import target

    await target(session, channel_id, lock=True)
    row = (
        await session.execute(
            text("""
        SELECT * FROM probe_edit WHERE id=:id AND channel_id=:key AND month=:month
        AND phase IN ('review','final') FOR UPDATE
    """),
            {"id": edit_id, "key": channel_id, "month": month()},
        )
    ).first()
    if not row:
        raise HTTPException(409, "待审记录不存在或已处理")
    if actor.subject in (row.author, row.reviewer):
        raise HTTPException(403, "出题、初审和终审人员必须不同")
    phase = (
        "rejected"
        if not body.approve
        else ("final" if row.item.startswith("C") and row.phase == "review" else "approved")
    )
    await session.execute(
        text("""
       UPDATE probe_edit SET reviewer=CASE WHEN phase='review' THEN :actor ELSE reviewer END,
         final_reviewer=CASE WHEN phase='final' THEN :actor END,
         phase=:phase,updated_at=now() WHERE id=:key
    """),
        {"actor": actor.subject, "key": edit_id, "phase": phase},
    )
    await audit.append(
        session,
        actor,
        "bank.review",
        "probe_edit",
        str(edit_id),
        after={"phase": phase},
        note=body.note,
    )
    gated = phase == "approved" and await session.scalar(
        text("SELECT gated FROM channel_control WHERE channel_id=:key"), {"key": channel_id}
    )
    await session.commit()
    if gated:
        from portal_api import channels

        app = request.app.state
        await channels.project(app.sessionmaker, admin, app.channel_box, channel_id)
    return phase
