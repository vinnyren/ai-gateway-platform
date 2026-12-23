"""渠道行锁串行化建档、抽检与复核。证据随审计事件追加，列表只读取摘要。"""

import asyncio
import uuid
from datetime import date, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.catalog import ComplianceLevel, ModelKind
from portal_api import audit
from portal_api.models import AuditLog, Channel, ChannelStatus
from portal_api.probes.banks import (
    SCORER,
    Calibration,
    EvidenceModel,
    Measurement,
    ProbeTrace,
    Scope,
    calibrate,
    score,
)
from portal_api.probes.editor import snapshot
from portal_api.probes.gateway import Scenario, collect, simulator

RESOURCE = "model_probe"
DIRECT = uuid.UUID("00000000-0000-4000-8000-000000000001")
CONTROL = uuid.UUID("00000000-0000-4000-8000-000000000002")


class ProbeReference(EvidenceModel):
    baseline: ProbeTrace
    positive: ProbeTrace
    negative: ProbeTrace


class ProbeChange(EvidenceModel):
    revision: int = Field(ge=0)
    note: str = Field(min_length=1, max_length=500, pattern=r"\S")


class ProfileIn(ProbeChange):
    evidence: ProbeReference | None = None


class ProbeRunIn(ProbeChange):
    scenario: Scenario | None = None
    evidence: ProbeTrace | None = None
    retest_of: int | None = None
    request_id: int | None = None


class ProbeReviewIn(ProbeChange):
    run_id: int


class ProbeSummary(BaseModel):
    kind: Literal["profile", "run", "review", "request"]
    channel_id: uuid.UUID
    model: str
    version: str
    dataset: str
    scorer: str
    source: str
    source_id: uuid.UUID
    sandbox: bool
    trigger: Literal["manual", "daily", "weekly", "retest", "rotation", "event"]
    scope: Scope
    profile_id: int | None = None
    trace_ids: list[uuid.UUID] = Field(default_factory=list)
    measurement: Measurement | None = None
    calibration: Calibration | None = None
    run_id: int | None = None
    request_id: int | None = None
    due: date | None = None


class ProbeEvent(ProbeSummary):
    id: int
    actor: str
    note: str | None
    created_at: datetime


Admission = Literal["expired", "awaiting", "sandbox", "hold", "eligible"]


class ProbeBoard(BaseModel):
    admission: Admission
    revision: int
    dataset: str
    scorer: str
    profile: ProbeEvent | None
    history: list[ProbeEvent]
    pending: list[int]
    reviewed: list[int]
    awaiting: list[int]


async def target(session: AsyncSession, channel_id: uuid.UUID, lock: bool = False) -> Channel:
    channel = await session.get(Channel, channel_id, with_for_update=lock, populate_existing=lock)
    if not channel:
        raise HTTPException(404, "找不到渠道")
    if channel.personal_connection_id is not None:
        raise HTTPException(403, "个人套餐仅允许本人在渠道或 Playground 手动调用")
    if channel.model_kind not in (ModelKind.LARGE_CHAT, ModelKind.SMALL_CHAT):
        raise HTTPException(422, "五库仅适用于对话模型")
    if lock and channel.status == ChannelStatus.ARCHIVED:
        raise HTTPException(409, "已归档渠道只读")
    return channel


async def board(
    session: AsyncSession, channel: Channel, at: datetime, revision: int | None = None
) -> ProbeBoard:
    rows = await session.execute(
        select(
            AuditLog.id,
            AuditLog.actor,
            AuditLog.note,
            AuditLog.occurred_at,
            AuditLog.after["summary"].label("summary"),
        )
        .where(AuditLog.resource_type == RESOURCE, AuditLog.resource_id == str(channel.id))
        .order_by(AuditLog.id.desc())
    )
    history = [
        ProbeEvent(id=r.id, actor=r.actor, note=r.note, created_at=r.occurred_at, **r.summary)
        for r in rows
    ]
    latest = history[0].id if history else 0
    if revision is not None and revision != latest:
        raise HTTPException(409, "档案或抽检记录已变更，请刷新")
    dataset, _ = await snapshot(session, channel.id, at.strftime("%Y-%m"))
    profile = next((e for e in history if e.kind == "profile"), None)
    if profile and (profile.version, profile.model, profile.dataset, profile.scorer) != (
        channel.upstream_model,
        channel.model,
        dataset,
        SCORER,
    ):
        profile = None
    if profile and not profile.sandbox:
        source = await session.get(Channel, profile.source_id)
        if not source or not _independent_source(source, channel):
            profile = None
    current = [e for e in history if profile and e.profile_id == profile.id]
    retested = {e.run_id for e in current if e.trigger == "retest"}
    reviewed = {e.run_id for e in current if e.kind == "review"}
    answered = {e.request_id for e in current if e.kind == "run"}
    unresolved = [
        e.id
        for e in current
        if e.kind == "run"
        and e.measurement
        and e.measurement.verdict != "pass"
        and e.id not in retested
    ]
    awaiting = [e.id for e in current if e.kind == "request" and e.id not in answered]
    admission: Admission
    if profile is None:
        admission = "expired"
    elif profile.sandbox:
        admission = "sandbox"
    elif unresolved:
        admission = "hold"
    elif awaiting or not any(
        e.kind == "run" and e.scope == "full" and e.measurement and e.measurement.verdict == "pass"
        for e in current
    ):
        admission = "awaiting"
    else:
        admission = "eligible"
    return ProbeBoard(
        admission=admission,
        revision=latest,
        dataset=dataset,
        scorer=SCORER,
        profile=profile,
        history=history,
        pending=[i for i in unresolved if i not in reviewed],
        reviewed=[i for i in unresolved if i in reviewed],
        awaiting=awaiting,
    )


async def save(
    session: AsyncSession,
    actor: audit.Actor,
    summary: ProbeSummary,
    note: str,
    evidence: ProbeReference | ProbeTrace | None = None,
) -> int:
    row = await audit.append(
        session,
        actor,
        "probe." + summary.kind,
        RESOURCE,
        str(summary.channel_id),
        after={
            "summary": summary.model_dump(mode="json"),
            "tag": "probe",
            "evidence": evidence.model_dump(mode="json") if evidence else None,
        },
        note=note.strip(),
    )
    return row.id


def _validate_trace(trace: ProbeTrace, state: ProbeBoard, channel: Channel, at: datetime) -> None:
    if any(trace.trace_id in e.trace_ids for e in state.history):
        raise HTTPException(409, "采样证据已经使用")
    captured = trace.captured_at.astimezone(at.tzinfo)
    if captured > at + timedelta(minutes=1) or captured.strftime("%Y-%m") != at.strftime("%Y-%m"):
        raise HTTPException(422, "采样时间不属于当前轮换期")
    if trace.dataset != state.dataset or trace.model != channel.model:
        raise HTTPException(422, "模型或题集与当前渠道不符")


def _same_endpoint(a: Channel, b: Channel) -> bool:
    if a.base_url and b.base_url:
        return urlsplit(a.base_url).hostname == urlsplit(b.base_url).hostname
    return not (a.base_url or b.base_url) and a.provider == b.provider


def _independent_source(source: Channel, channel: Channel) -> bool:
    return (
        source.id != channel.id
        and source.status == ChannelStatus.ACTIVE
        and source.compliance_level == ComplianceLevel.OFFICIAL
        and source.upstream_model == channel.upstream_model
        and source.model.removeprefix("exp/") == channel.model.removeprefix("exp/")
        and source.model_kind in (ModelKind.LARGE_CHAT, ModelKind.SMALL_CHAT)
        and not _same_endpoint(source, channel)
    )


async def profile(
    session: AsyncSession,
    actor: audit.Actor,
    channel: Channel,
    state: ProbeBoard,
    body: ProfileIn,
    at: datetime,
    *,
    rotation: bool = False,
) -> int:
    dataset, items = await snapshot(session, channel.id, at.strftime("%Y-%m"))
    evidence = body.evidence
    if state.pending or state.reviewed or state.awaiting:
        raise HTTPException(409, "请先处理当前档案中的待办")
    if state.profile and not state.profile.sandbox and not evidence:
        raise HTTPException(409, "授权档案不能被演练覆盖")
    if evidence:
        source = await session.get(Channel, evidence.baseline.channel_id)
        control = await session.get(Channel, evidence.negative.channel_id)
        if (
            not source
            or not control
            or control.upstream_model != evidence.negative.version
            or control.status != ChannelStatus.ACTIVE
            or not _independent_source(source, channel)
            or control.model.removeprefix("exp/") != channel.model.removeprefix("exp/")
            or control.model_kind not in (ModelKind.LARGE_CHAT, ModelKind.SMALL_CHAT)
            or evidence.positive.channel_id != source.id
            or evidence.negative.channel_id == channel.id
            or evidence.negative.version == channel.upstream_model
            or evidence.baseline.version != channel.upstream_model
            or evidence.positive.version != channel.upstream_model
        ):
            raise HTTPException(422, "需独立的官方直连基准和正样本，以及不同版本的负样本")
        name = source.name
    else:

        def prepare() -> ProbeReference:
            return ProbeReference(
                baseline=collect(
                    simulator("normal"),
                    DIRECT,
                    channel.model,
                    channel.upstream_model,
                    at,
                    "full",
                    items,
                    dataset,
                ),
                positive=collect(
                    simulator("normal"),
                    DIRECT,
                    channel.model,
                    channel.upstream_model,
                    at,
                    "full",
                    items,
                    dataset,
                ),
                negative=collect(
                    simulator("degraded"),
                    CONTROL,
                    channel.model,
                    "control-small",
                    at,
                    "full",
                    items,
                    dataset,
                ),
            )

        evidence = await asyncio.to_thread(prepare)
        name = "本地独立模拟基准"
    traces = [evidence.baseline, evidence.positive, evidence.negative]
    for trace in traces:
        _validate_trace(trace, state, channel, at)
    if len({t.trace_id for t in traces}) != 3:
        raise HTTPException(422, "基准和正负样本须分别采集")
    result, calibration = calibrate(*traces, custom=items)
    summary = ProbeSummary(
        kind="profile",
        channel_id=channel.id,
        model=channel.model,
        version=channel.upstream_model,
        dataset=state.dataset,
        scorer=SCORER,
        source=name,
        source_id=evidence.baseline.channel_id,
        sandbox=body.evidence is None,
        trigger="rotation" if rotation else "manual",
        scope="full",
        calibration=calibration,
        measurement=result,
        trace_ids=[t.trace_id for t in traces],
    )
    return await save(session, actor, summary, body.note, evidence)


def _current(state: ProbeBoard) -> ProbeEvent:
    if not state.profile:
        raise HTTPException(409, "模型版本或题集已变化，请重新建档")
    return state.profile


def _derived(base: ProbeEvent) -> ProbeSummary:
    return ProbeSummary(
        kind="run",
        channel_id=base.channel_id,
        model=base.model,
        version=base.version,
        dataset=base.dataset,
        scorer=base.scorer,
        source=base.source,
        source_id=base.source_id,
        sandbox=base.sandbox,
        trigger="manual",
        scope="full",
        profile_id=base.id,
    )


async def review(
    session: AsyncSession, actor: audit.Actor, state: ProbeBoard, body: ProbeReviewIn
) -> int:
    if body.run_id not in state.pending:
        raise HTTPException(409, "该记录不在待复核队列")
    summary = _derived(_current(state))
    summary.kind = "review"
    summary.run_id = body.run_id
    return await save(session, actor, summary, body.note)


async def run(
    session: AsyncSession,
    actor: audit.Actor,
    channel: Channel,
    state: ProbeBoard,
    body: ProbeRunIn,
    at: datetime,
    *,
    scheduled: bool = False,
    event: bool = False,
) -> int:
    base = _current(state)
    summary = _derived(base)
    if scheduled:
        summary.due = at.date()
        weekly = at.weekday() == 0
        summary.trigger = "weekly" if weekly else "daily"
        summary.scope = "full" if weekly or state.pending or state.reviewed else "daily"
    if event:
        summary.trigger = "event"
    if (scheduled or event) and not base.sandbox:
        summary.kind = "request"
        return await save(session, actor, summary, body.note)
    if body.retest_of is not None:
        if body.retest_of not in state.reviewed or body.request_id is not None:
            raise HTTPException(409, "仅允许复测本档案已复核的异常")
        summary.trigger = "retest"
        summary.run_id = body.retest_of
    if body.request_id is not None:
        if body.request_id not in state.awaiting:
            raise HTTPException(409, "抽检任务已处理或不存在")
        job = next(e for e in state.history if e.id == body.request_id)
        summary.trigger, summary.scope, summary.request_id = job.trigger, job.scope, job.id
    dataset, items = await snapshot(session, channel.id, at.strftime("%Y-%m"))
    if summary.scope == "daily":
        items = [q for q in items if q.bank in ("F", "R")]
    trace = body.evidence
    if base.sandbox:
        if trace is not None or body.scenario is None:
            raise HTTPException(422, "演练档案只允许模拟抽检")
        trace = await asyncio.to_thread(
            collect,
            simulator(body.scenario),
            channel.id,
            channel.model,
            channel.upstream_model,
            at,
            summary.scope,
            items,
            dataset,
        )
    elif trace is None or body.scenario is not None:
        raise HTTPException(422, "正式档案仅接受经授权的采样证据")
    _validate_trace(trace, state, channel, at)
    if trace.version != base.version or trace.channel_id != channel.id:
        raise HTTPException(422, "抽检渠道或标称版本不符")
    if not base.sandbox:
        start = next(
            (
                r.created_at
                for r in state.history
                if r.id == body.request_id
                or (body.retest_of and r.kind == "review" and r.run_id == body.retest_of)
            ),
            base.created_at,
        )
        if trace.captured_at < start:
            raise HTTPException(422, "采样证据早于任务")
    data = await session.scalar(
        select(AuditLog.after["evidence"]["baseline"]).where(AuditLog.id == base.id)
    )
    reference = ProbeTrace.model_validate(data)
    summary.measurement = score(trace, reference, summary.scope, base.calibration, items)
    summary.trace_ids = [trace.trace_id]
    return await save(session, actor, summary, body.note, trace)
