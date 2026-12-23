"""只读服务状态及公告订阅。公开对象不含操作人、审计备注、客户和上游标识。"""

from datetime import UTC, datetime, timedelta
from typing import Literal
from xml.etree import ElementTree as ET

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from portal_api import audit
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.models import AuditLog

router = APIRouter(prefix="/api/v1/status")
SCOPE = "public_status"
Component = Literal["接口服务", "计量与结算", "管理工作台"]
State = Literal["处理中", "恢复观察", "已恢复", "计划维护", "取消维护"]


class Bulletin(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    component: Component
    state: State
    message: str = Field(min_length=2, max_length=320)
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None


class Publish(Bulletin):
    note: str = Field(min_length=1, max_length=200)
    revision: int = Field(ge=0)


class StoredEvent(BaseModel):
    revision: int
    bulletin: Bulletin


class PublicEvent(Bulletin):
    published_at: datetime


class StatusOverview(BaseModel):
    revision: int
    as_of: datetime
    calls: str
    events: list[PublicEvent]


async def current(session: SessionDep) -> tuple[int, list[PublicEvent]]:
    events = (
        await session.execute(
            select(AuditLog.after, AuditLog.occurred_at)
            .where(AuditLog.resource_type == SCOPE)
            .order_by(AuditLog.id.desc())
            .limit(50)
        )
    ).all()
    records = [(StoredEvent.model_validate(data), stamp) for data, stamp in events]
    return (
        records[0][0].revision if records else 0,
        [PublicEvent(published_at=stamp, **item.bulletin.model_dump()) for item, stamp in records],
    )


@router.get("")
async def overview(session: SessionDep) -> StatusOverview:
    revision, events = await current(session)
    now = datetime.now(UTC)
    calls, ok = (
        await session.execute(
            text("""
        SELECT count(*),count(*) FILTER (WHERE succeeded) FROM usage_record
        WHERE occurred_at>=:since AND occurred_at<:now AND model NOT LIKE 'exp/%'
    """),
            {"since": now - timedelta(minutes=15), "now": now},
        )
    ).one()
    return StatusOverview(
        revision=revision,
        as_of=now,
        calls="样本不足" if calls < 20 else ("未见失败" if calls == ok else "存在失败"),
        events=events,
    )


@router.post("")
async def publish(
    body: Publish, request: Request, session: SessionDep, principal: PrincipalDep, actor: ActorDep
) -> dict[str, int]:
    for permission in ("read", "retry"):
        await require(request, session, principal, None, "maintenance", permission)
    if body.state == "计划维护":
        if (
            not body.start
            or not body.end
            or body.start >= body.end
            or body.end <= datetime.now(UTC)
        ):
            raise HTTPException(422, "请填写有效维护起止时间")
    elif body.start or body.end:
        raise HTTPException(422, "仅计划维护可指定时间")
    await session.execute(text("SELECT pg_advisory_xact_lock(7931,1)"))
    revision, _ = await current(session)
    if revision != body.revision:
        raise HTTPException(409, "公告已更新，请刷新后核对")
    await audit.append(
        session,
        actor,
        "status.publish",
        SCOPE,
        body.component,
        after={
            "bulletin": body.model_dump(mode="json", exclude={"note", "revision"}),
            "revision": revision + 1,
        },
        note=body.note,
    )
    await session.execute(
        text("""
        INSERT INTO customer_notification(id,customer_org_id,kind,title,body)
        SELECT gen_random_uuid(),id,'status_bulletin',:title,:message
        FROM customer_org WHERE status='active'
    """),
        {"title": f"{body.component} · {body.state}", "message": body.message},
    )
    await session.commit()
    return {"revision": revision + 1}


@router.get("/feed.xml", response_class=Response)
async def feed(session: SessionDep) -> Response:
    version, events = await current(session)
    root = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
    ET.SubElement(root, "title").text = "平台服务状态"
    ET.SubElement(root, "id").text = "urn:shuheng:status"
    ET.SubElement(ET.SubElement(root, "author"), "name").text = "平台运维"
    ET.SubElement(root, "updated").text = (
        events[0].published_at if events else datetime.now(UTC)
    ).isoformat()
    for i, e in enumerate(events):
        entry = ET.SubElement(root, "entry")
        ET.SubElement(entry, "id").text = f"urn:shuheng:status:{version - i}"
        ET.SubElement(entry, "updated").text = e.published_at.isoformat()
        ET.SubElement(entry, "title").text = e.component + " · " + e.state
        times = f" {e.start.isoformat()} — {e.end.isoformat()}" if e.start and e.end else ""
        ET.SubElement(entry, "content", type="text").text = e.message + times
    return Response(
        ET.tostring(root, encoding="utf-8", xml_declaration=True), media_type="application/atom+xml"
    )


class Verification(BaseModel):
    model: str
    verdict: str
    last_at: datetime | None = None


@router.get("/verification")
async def verification(session: SessionDep) -> list[Verification]:
    """对公开别名汇总，任一正式渠道缺证时均不声称整体通过。"""
    from gw_domain.catalog import ComplianceLevel
    from gw_domain.price_book import DEFAULT_TIER
    from portal_api import catalog
    from portal_api.models import Channel, ChannelStatus
    from portal_api.probes import service

    public = await catalog.marketplace(session, DEFAULT_TIER)
    by_model: dict[str, list[service.ProbeBoard]] = {}
    now = datetime.now(UTC)
    query = select(Channel).where(
        Channel.model.in_([m.model for m in public.models]),
        Channel.status == ChannelStatus.ACTIVE,
        Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
    )
    for channel in await session.scalars(query):
        if channel.model_kind.mode == "chat":
            by_model.setdefault(channel.model, []).append(
                await service.board(session, channel, now)
            )
    result = []
    for item in public.models:
        boards = by_model.get(item.model, [])
        times = [
            event.created_at
            for board in boards
            if board.profile and not board.profile.sandbox
            for event in board.history
            if event.kind == "run" and event.profile_id == board.profile.id and not event.sandbox
        ]
        verdict = "暂无正式结论"
        if item.model_kind and item.model_kind.mode != "chat":
            verdict = "不适用对话探针"
        elif any(b.admission == "hold" for b in boards):
            verdict = "有待复核结果"
        elif boards and times and all(b.admission == "eligible" for b in boards):
            verdict = "通过当前验真"
        result.append(
            Verification(model=item.model, verdict=verdict, last_at=max(times, default=None))
        )
    return result
