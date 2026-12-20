"""内容安全 API（方案 5.12）：关键词表、冻结阈值、命中记录、人工冻结与解除冻结申请。

解除冻结走通用审批（/api/v1/approvals/{id}/approve）。
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError

from gw_contracts import valkey
from gw_contracts.content_policy import (
    KEY,
    RESOURCE,
    ContentPolicy,
    PublishedContent,
    publish_content,
)
from portal_api import approvals, audit, behavior, gateway_resources, governance
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require, require_org
from portal_api.api.schemas import (
    ApprovalOut,
    CustomerOrgOut,
    ModerationEventOut,
    ModerationSettingsIn,
    ModerationSettingsOut,
    ModerationTermIn,
    ModerationTermOut,
    NoteIn,
    ReasonIn,
)
from portal_api.customer import load_org
from portal_api.models import (
    ApiToken,
    Approval,
    AuditLog,
    Channel,
    CustomerOrg,
    ModerationEvent,
    ModerationTerm,
)
from portal_api.moderation import APPEAL, ORG_UNFREEZE, Appeal, freeze, set_threshold, threshold

router = APIRouter(prefix="/api/v1", tags=["moderation"])


@router.get("/moderation/terms", response_model=list[ModerationTermOut])
async def list_terms(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ModerationTerm]:
    await require(request, session, principal, None, "moderation", "read")
    return list(await session.scalars(select(ModerationTerm).order_by(ModerationTerm.term)))


@router.post(
    "/moderation/terms", response_model=ModerationTermOut, status_code=status.HTTP_201_CREATED
)
async def add_term(
    body: ModerationTermIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ModerationTerm:
    await require(request, session, principal, None, "moderation", "manage_terms")
    term = ModerationTerm(term=body.term.strip(), label=body.label, created_by=actor.subject)
    session.add(term)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "term already exists") from exc
    await audit.append(
        session,
        actor,
        "moderation_term.add",
        "moderation_term",
        str(term.id),
        after={"term": term.term, "label": term.label},
        note=body.note,
    )
    await session.commit()
    return term


@router.delete("/moderation/terms/{term_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_term(
    term_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> None:
    await require(request, session, principal, None, "moderation", "manage_terms")
    term = await session.get(ModerationTerm, term_id, with_for_update=True)
    if term is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "term not found")
    await audit.append(
        session,
        actor,
        "moderation_term.delete",
        "moderation_term",
        str(term.id),
        before={"term": term.term, "label": term.label},
    )
    await session.delete(term)
    await session.commit()


@router.get("/moderation/settings", response_model=ModerationSettingsOut)
async def get_settings(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> ModerationSettingsOut:
    await require(request, session, principal, None, "moderation", "read")
    return ModerationSettingsOut(freeze_threshold=await threshold(session))


@router.put("/moderation/settings", response_model=ModerationSettingsOut)
async def put_settings(
    body: ModerationSettingsIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ModerationSettingsOut:
    await require(request, session, principal, None, "moderation", "configure")
    value = await set_threshold(session, actor, body.freeze_threshold, body.note)
    await session.commit()
    return ModerationSettingsOut(freeze_threshold=value)


def _events(org_id: uuid.UUID | None, since: datetime | None) -> Select[ModerationEvent]:
    query = select(ModerationEvent).order_by(ModerationEvent.occurred_at.desc()).limit(500)
    if org_id is not None:
        query = query.where(ModerationEvent.customer_org_id == org_id)
    if since is not None:
        query = query.where(ModerationEvent.occurred_at >= since)
    return query


@router.get("/moderation/events", response_model=list[ModerationEventOut])
async def list_events(
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    customer_org_id: uuid.UUID | None = None,
    since: datetime | None = None,
) -> list[ModerationEventOut]:
    await require(request, session, principal, None, "moderation", "read")
    return await _reviewed(session, _events(customer_org_id, since))


@router.get("/customer-orgs/{org_id}/moderation-events", response_model=list[ModerationEventOut])
async def list_org_events(
    org_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    since: datetime | None = None,
) -> list[ModerationEventOut]:
    await load_org(session, org_id)
    await require_org(request, session, principal, org_id, "moderation", "read_own")
    return await _reviewed(session, _events(org_id, since))


async def _reviewed(
    session: SessionDep, query: Select[ModerationEvent]
) -> list[ModerationEventOut]:
    records = list(await session.scalars(query))
    decisions = await session.execute(
        select(Approval.target_id, Approval.status).where(
            Approval.type == APPEAL.type,
            Approval.target_id.in_([row.event_id for row in records]),
        )
    )
    states = {target: status for target, status in decisions}
    return [
        ModerationEventOut.model_validate(row).model_copy(
            update={"appeal": states.get(row.event_id)}
        )
        for row in records
    ]


@router.post("/customer-orgs/{org_id}/moderation-events/{event_id}/appeal", status_code=204)
async def appeal(
    org_id: uuid.UUID,
    event_id: str,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> None:
    await require_org(request, session, principal, org_id, *APPEAL.submit_permission)
    event = await session.scalar(
        select(ModerationEvent)
        .where(ModerationEvent.event_id == event_id, ModerationEvent.customer_org_id == org_id)
        .with_for_update()
    )
    if not event:
        raise HTTPException(404, "审核事件不存在")
    if await session.scalar(
        select(Approval.id).where(Approval.type == APPEAL.type, Approval.target_id == event_id)
    ):
        raise HTTPException(409, "此事件已提交申诉，请查看复核状态")
    try:
        await approvals.submit(
            session, actor, APPEAL, event_id, Appeal(), "内容误判复核 · " + event.call_id
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()


@router.post("/customer-orgs/{org_id}/freeze", response_model=CustomerOrgOut)
async def freeze_org(
    org_id: uuid.UUID,
    body: NoteIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> CustomerOrg:
    await require(request, session, principal, None, "moderation", "freeze")
    org = await load_org(session, org_id, lock=True)
    await freeze(session, actor, org, body.note)
    await session.commit()
    return org


@router.post(
    "/customer-orgs/{org_id}/unfreeze-requests",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
async def request_unfreeze(
    org_id: uuid.UUID,
    body: ReasonIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> Approval:
    await require(request, session, principal, None, *ORG_UNFREEZE.submit_permission)
    try:
        payload = approvals.parse_payload(ORG_UNFREEZE, {})
        approval = await approvals.submit(
            session, actor, ORG_UNFREEZE, str(org_id), payload, body.reason
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(exc.code, str(exc)) from exc
    await session.commit()
    return approval


class ScreeningHistory(PublishedContent):
    actor: str
    at: datetime
    note: str


class ScreeningState(BaseModel):
    current: PublishedContent
    delivered: int | None
    history: list[ScreeningHistory]


class ScreeningTest(BaseModel):
    policy: ContentPolicy
    sample: str = Field(min_length=1, max_length=4096)


class ScreeningPreview(BaseModel):
    review_ms: int | None
    labels: list[str]
    masked: str
    historical_matches: int
    historical_total: int


class ScreeningRelease(BaseModel):
    previous: int
    policy: ContentPolicy
    note: str = Field(min_length=1, max_length=500, pattern=r"\S")


@router.get("/moderation/policy")
async def screening_state(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> ScreeningState:
    await require(request, session, principal, None, "moderation", "read")
    events = await session.scalars(
        select(AuditLog)
        .where(AuditLog.resource_type == RESOURCE, AuditLog.resource_id == "active")
        .order_by(AuditLog.id.desc())
        .limit(10)
    )
    history = [
        ScreeningHistory(
            version=e.id,
            actor=e.actor,
            at=e.occurred_at,
            note=e.note or "",
            policy=ContentPolicy.model_validate(e.after),
        )
        for e in events
    ]
    current = (
        PublishedContent(version=history[0].version, policy=history[0].policy)
        if history
        else PublishedContent(version=0, policy=ContentPolicy())
    )
    delivered = None
    if current.version:
        config = request.app.state.settings
        try:
            async with (
                asyncio.timeout(0.5),
                valkey.connect(config.gateway_valkey_url or config.valkey_url) as cache,
            ):
                raw = await cache.get(KEY)
                delivered = PublishedContent.model_validate_json(raw).version if raw else 0
        except (RedisError, TimeoutError, ValueError):
            pass
    return ScreeningState(current=current, delivered=delivered, history=history)


@router.post("/moderation/policy/trial")
async def screening_trial(
    body: ScreeningTest,
    admin: LiteLLMDep,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ScreeningPreview:
    from gw_contracts.content_policy import PATTERNS

    await require(request, session, principal, None, "moderation", "configure")
    if not body.sample.strip():
        raise HTTPException(422, "请输入脱敏试样")
    policy = body.policy
    review_ms = None
    if policy.service:
        if policy.inbound == policy.outbound == "off":
            raise HTTPException(422, "请至少启用一个检测方向")
        try:
            probe = await gateway_resources.remote_call(admin, "POST", "/gw/moderation/probe")
            review_ms = probe.get("elapsed_ms") if isinstance(probe, dict) else None
            if type(review_ms) is not int or review_ms < 0:
                raise ValueError
        except (HTTPException, ValueError):
            raise HTTPException(
                409, "外审双向探测未通过，请检查网关服务登记、连通性和常规试样是否被误拦截"
            ) from None
    await governance.lock(session, RESOURCE)
    active = await governance.latest_event(session, RESOURCE, "active")
    signals = [PATTERNS[k][0] for k in policy.detectors]
    directions = [
        s for s, m in (("input", policy.inbound), ("output", policy.outbound)) if m != "off"
    ]
    query = select(
        func.count(), func.count().filter(ModerationEvent.labels.overlap(signals))
    ).where(
        ModerationEvent.occurred_at >= datetime.now(UTC) - timedelta(days=30),
        ModerationEvent.stage.in_(directions),
    )
    if policy.organization:
        query = query.where(ModerationEvent.customer_org_id == policy.organization)
    if policy.token:
        query = query.where(ModerationEvent.token_id == str(policy.token))
    if policy.model:
        query = query.where(ModerationEvent.model == policy.model)
    total, matches = (await session.execute(query)).one()
    await audit.append(
        session,
        actor,
        "moderation.trial",
        "content_trial",
        actor.subject,
        after={
            "version": active.id if active else 0,
            "policy": policy.model_dump(mode="json"),
            "matches": matches,
            "review_ms": review_ms,
            "total": total,
        },
    )
    await session.commit()
    return ScreeningPreview(
        review_ms=review_ms,
        labels=policy.labels(body.sample),
        masked=policy.mask(body.sample),
        historical_matches=matches,
        historical_total=total,
    )


@router.put("/moderation/policy", status_code=204)
async def screening_release(
    body: ScreeningRelease,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> None:
    await require(request, session, principal, None, "moderation", "configure")
    await governance.lock(session, RESOURCE)
    active = await governance.latest_event(session, RESOURCE, "active")
    if body.previous != (active.id if active else 0):
        raise HTTPException(409, "审核策略已更新，请重新加载")
    policy = body.policy
    trial = await governance.latest_event(session, "content_trial", actor.subject)
    if (
        not trial
        or trial.realm != actor.realm
        or not trial.after
        or trial.occurred_at < datetime.now(UTC) - timedelta(minutes=30)
        or (policy.service and type(trial.after.get("review_ms")) is not int)
        or trial.after.get("version") != body.previous
        or trial.after.get("policy") != policy.model_dump(mode="json")
    ):
        raise HTTPException(409, "请先用当前版本试验相同的审核设置，结果有效期为 30 分钟")
    if policy.organization and not await session.get(CustomerOrg, policy.organization):
        raise HTTPException(409, "客户组织不存在")
    if policy.token:
        token = await session.get(ApiToken, policy.token)
        if not token or token.customer_org_id != policy.organization:
            raise HTTPException(409, "令牌与客户不匹配")
    if policy.model and not await session.scalar(
        select(Channel.id).where(Channel.model == policy.model).limit(1)
    ):
        raise HTTPException(409, "模型未登记渠道")
    entry = await audit.append(
        session,
        actor,
        "moderation.policy",
        RESOURCE,
        "active",
        before=active.after if active else None,
        after=body.policy.model_dump(mode="json"),
        note=body.note,
    )
    record = PublishedContent(version=entry.id, policy=body.policy)
    await session.commit()
    config = request.app.state.settings
    try:
        async with (
            asyncio.timeout(0.5),
            valkey.connect(config.gateway_valkey_url or config.valkey_url) as cache,
        ):
            await publish_content(cache, record)
    except (RedisError, TimeoutError, ValueError):
        # 已提交的版本由 worker 补投；界面区分已保存与已送达。
        return


@router.get("/moderation/behavior")
async def behavior_controls(
    request: Request, principal: PrincipalDep, session: SessionDep
) -> behavior.BehaviorBoard:
    await require(request, session, principal, None, "moderation", "read")
    return await behavior.board(session)


@router.put("/moderation/behavior", status_code=204)
async def behavior_update(
    request: Request,
    principal: PrincipalDep,
    session: SessionDep,
    actor: ActorDep,
    body: behavior.ControlChange,
) -> None:
    await require(request, session, principal, None, "moderation", "configure")
    await behavior.save(session, actor, body)
