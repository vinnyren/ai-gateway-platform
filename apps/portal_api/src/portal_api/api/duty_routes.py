"""按班次分送的值班箱。接收记录只证明到达本地收件箱。"""

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import text

from portal_api import audit, run_center
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require


async def _read(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    await require(request, session, principal, None, "maintenance", "read")


async def _write(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    await require(request, session, principal, None, "maintenance", "retry")


router = APIRouter(prefix="/duty", dependencies=[Depends(_read)])
WRITE = [Depends(_write)]
Medium = Literal["邮件", "IM", "电话", "Webhook"]


class DutyAction(BaseModel, extra="forbid", str_strip_whitespace=True):
    note: str = Field(min_length=1, max_length=200)


class DutyShift(BaseModel, str_strip_whitespace=True):
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    primary_name: str = Field(min_length=1, max_length=60)
    backup_name: str = Field(min_length=1, max_length=60)
    media: list[Medium] = Field(min_length=1, max_length=4)


class DutyEdit(DutyAction, DutyShift):
    pass


class DutySlot(DutyShift):
    id: int


class DutyReceipt(BaseModel):
    id: int
    label: str
    source: str
    event_key: str
    level: str
    summary: str
    medium: str
    recipient: str
    received_at: datetime
    confirmed_by: str | None
    confirmed_at: datetime | None


class DutyBoard(BaseModel):
    shifts: list[DutySlot]
    receipts: list[DutyReceipt]


def _visible(request: Request) -> dict[str, str]:
    internal = request.app.state.settings.internal_control_enabled
    return {
        **{k: v.label for k, v in run_center.TASKS.items() if run_center.visible(k, internal)},
        "drill": "值班演练",
        "supply": "渠道处置",
    }


@router.get("")
async def board(request: Request, session: SessionDep) -> DutyBoard:
    shifts = await session.execute(
        text("""
        SELECT * FROM duty_shift WHERE cancelled_at IS NULL AND ends_at>now()
        ORDER BY starts_at LIMIT 100
    """)
    )
    visible = _visible(request)
    receipts = await session.execute(
        text("""
            SELECT * FROM duty_receipt WHERE source=ANY(CAST(:visible AS text[]))
            ORDER BY id DESC LIMIT 100
        """),
        {"visible": list(visible)},
    )
    return DutyBoard(
        shifts=[DutySlot.model_validate(s) for s in shifts.mappings()],
        receipts=[DutyReceipt(**r, label=visible[r.source]) for r in receipts.mappings()],
    )


@router.post("/shifts", dependencies=WRITE)
async def add_shift(body: DutyEdit, session: SessionDep, actor: ActorDep) -> int:
    if body.starts_at >= body.ends_at or body.ends_at <= datetime.now(UTC):
        raise HTTPException(422, "班次必须有有效起止时间，结束时间应晚于当前时间")
    if body.primary_name == body.backup_name or len(set(body.media)) != len(body.media):
        raise HTTPException(422, "主备值班人不能相同，通知渠道不能重复")
    data = body.model_dump(exclude={"note"})
    await session.execute(text("SELECT pg_advisory_xact_lock(7931,50)"))
    if await session.scalar(
        text("""
        SELECT EXISTS(SELECT FROM duty_shift
        WHERE cancelled_at IS NULL AND starts_at<:ends_at AND ends_at>:starts_at)
    """),
        data,
    ):
        raise HTTPException(409, "已有值班计划覆盖该时段，请调整起止时间")
    key = int(
        (
            await session.execute(
                text("""
        INSERT INTO duty_shift(starts_at,ends_at,primary_name,backup_name,media)
        VALUES(:starts_at,:ends_at,:primary_name,:backup_name,:media) RETURNING id
    """),
                data,
            )
        ).scalar_one()
    )
    await audit.append(
        session, actor, "duty.create", "duty_shift", str(key), after=data, note=body.note
    )
    await session.commit()
    return key


@router.post("/shifts/{shift_id}/cancel", dependencies=WRITE)
async def cancel_shift(
    shift_id: int, body: DutyAction, session: SessionDep, actor: ActorDep
) -> int:
    found = await session.scalar(
        text("""
        UPDATE duty_shift SET cancelled_at=now() WHERE id=:key
        AND cancelled_at IS NULL AND ends_at>now() RETURNING id
    """),
        {"key": shift_id},
    )
    if not found:
        raise HTTPException(409, "班次已结束或取消，请刷新")
    await audit.append(session, actor, "duty.cancel", "duty_shift", str(shift_id), note=body.note)
    await session.commit()
    return shift_id


@router.post("/drill", dependencies=WRITE)
async def drill(body: DutyAction, session: SessionDep, actor: ActorDep) -> str:
    key = str(uuid.uuid4())
    await session.execute(
        text("SELECT dispatch_duty('drill',:key,'P1','主备接收测试')"), {"key": key}
    )
    await audit.append(session, actor, "duty.drill", "duty_drill", key, note=body.note)
    await session.commit()
    return key


@router.post("/receipts/{receipt_id}/confirm", dependencies=WRITE)
async def confirm(
    receipt_id: int, body: DutyAction, request: Request, session: SessionDep, actor: ActorDep
) -> int:
    found = await session.scalar(
        text("""
        UPDATE duty_receipt SET confirmed_by=:actor,confirmed_at=now()
        WHERE id=:key AND source=ANY(CAST(:visible AS text[]))
        AND confirmed_at IS NULL RETURNING id
    """),
        {"key": receipt_id, "actor": actor.subject, "visible": list(_visible(request))},
    )
    if not found:
        raise HTTPException(409, "回执已核验或不可见，请刷新")
    await audit.append(
        session, actor, "duty.confirm", "duty_receipt", str(receipt_id), note=body.note
    )
    await session.commit()
    return receipt_id
