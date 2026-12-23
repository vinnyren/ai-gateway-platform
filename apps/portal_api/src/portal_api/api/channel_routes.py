"""渠道管理（cleanroom/channels.md）与部门的内部实验权限（ADR-0018）。

写库提交后立即投影；投影失败不回滚，接口照常返回，projection_error 给出原因，
由 project-channels 任务重试。
"""

import re
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.litellm_admin import LiteLLMAdminError
from gw_domain.catalog import ChannelRuleError, ComplianceLevel, check_channel, team_groups
from portal_api import (
    audit,
    channels,
    internal_models,
    projection,
    service_endpoints,
    supplier,
    token_issue,
)
from portal_api.api import release_routes, supplier_routes, supply_routes
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.api.schemas import (
    ChannelHealthOut,
    ChannelIn,
    ChannelLimits,
    ChannelOut,
    ChannelPatch,
    ChannelSecretIn,
    DepartmentOut,
    ExperimentAccessIn,
    ModelListingIn,
)
from portal_api.models import Channel, ChannelStatus, Department
from portal_api.release_models import ReleaseBinding

router = APIRouter(prefix="/api/v1")
router.include_router(release_routes.router)
router.include_router(supply_routes.router)
router.include_router(supplier_routes.router)


def _out(channel: Channel) -> ChannelOut:
    return ChannelOut(
        id=channel.id,
        personal_plan=channel.personal_connection_id is not None,
        **channels.state(channel),
        projected_at=channel.projected_at,
        projection_error=channel.projection_error,
        created_by=channel.created_by,
        created_at=channel.created_at,
        updated_at=channel.updated_at,
    )


def _http(exc: channels.ChannelError | ChannelRuleError) -> HTTPException:
    if isinstance(exc, channels.ChannelError):
        return HTTPException(exc.status, exc.detail)
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


def _box(request: Request) -> channels.SecretBox:
    box: channels.SecretBox | None = request.app.state.channel_box
    if box is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "channel KEK is not configured")
    return box


async def _require_manage(
    request: Request, session: SessionDep, principal: PrincipalDep, level: ComplianceLevel
) -> None:
    await require(request, session, principal, None, "channel", "manage")
    if level is ComplianceLevel.INTERNAL_EXPERIMENT:
        # 内部实验渠道（订阅号池）只有平台管理员能建、能改（方案 13 风险表）
        await require(request, session, principal, None, "channel", "manage_experiment")


async def _project(request: Request, litellm: LiteLLMDep, channel_id: uuid.UUID) -> Channel:
    await channels.project(
        request.app.state.sessionmaker, litellm, request.app.state.channel_box, channel_id
    )
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with sessionmaker() as session:
        channel = await session.get(Channel, channel_id)
    assert channel is not None
    return channel


@router.get("/supplier-endpoints")
async def supplier_endpoints(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[str]:
    await require(request, session, principal, None, "channel", "read")
    return sorted(
        supplier.plan_bases(await service_endpoints.configured(session, request.app.state.settings))
    )


@router.get("/channels", response_model=list[ChannelOut])
async def list_channels(
    request: Request, session: SessionDep, principal: PrincipalDep
) -> list[ChannelOut]:
    await require(request, session, principal, None, "channel", "read")
    query = select(Channel).order_by(Channel.model, Channel.name)
    scope = await internal_models.scope_for(request, session)
    if not scope or not await internal_models.visible(request, session, principal):
        query = query.where(Channel.personal_connection_id.is_(None))
    rows = await session.scalars(query)
    return [_out(c) for c in rows]


@router.get("/channels/{channel_id}", response_model=ChannelOut)
async def get_channel(
    channel_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> ChannelOut:
    await require(request, session, principal, None, "channel", "read")
    channel = await session.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "channel not found")
    scope = await internal_models.scope_for(request, session)
    if channel.personal_connection_id is not None and (
        not scope or not await internal_models.visible(request, session, principal)
    ):
        raise HTTPException(403, "个人套餐无查看权限")
    return _out(channel)


@router.post("/channels", response_model=ChannelOut, status_code=status.HTTP_201_CREATED)
async def create_channel(
    body: ChannelIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> ChannelOut:
    await _require_manage(request, session, principal, body.compliance_level)
    scope = await internal_models.scope_for(request, session)
    connection = None
    if body.personal_connection_id:
        await internal_models.authorize_write(request, session, principal)
        await require(request, session, principal, None, "catalog", "manage")
        if not scope:
            raise HTTPException(403, "未启用内部使用范围")
        await scope.guard(session, request)
        connection = scope.connections.get(body.personal_connection_id)
        if not connection or connection.personal_owner != principal.subject:
            raise HTTPException(403, "请选择本人的套餐渠道")
        if (
            body.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT
            or body.provider.value != "openai_compatible"
            or body.base_url != connection.base_url
            or body.secret is not None
            or not re.fullmatch(r"exp/[a-z0-9][a-z0-9-]{0,52}", body.model)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,79}", body.upstream_model)
            or body.model_kind.mode != "chat"
            or body.max_retries != 0
            or not 1 <= (body.rpm or 0) <= 6
            or not 10 <= (body.timeout_seconds or 0) <= 120
        ):
            raise HTTPException(422, "请核对内部模型标识、对话协议、端点、限额和超时")
    elif (
        scope
        and body.compliance_level == ComplianceLevel.INTERNAL_EXPERIMENT
        and (body.base_url or "").rstrip("/")
        in (
            supplier.plan_bases(
                await service_endpoints.configured(session, request.app.state.settings)
            )
            | {c.base_url for c in scope.connections.values()}
        )
    ):
        raise HTTPException(422, "请通过个人套餐连接添加内部模型")
    if scope and (body.name in scope.names or body.model in scope.models):
        raise HTTPException(409, "渠道或模型标识已存在")
    prod = request.app.state.settings.env == "prod"
    try:
        check_channel(body.name, body.model, body.compliance_level)
        channels.check_base_url(body.base_url, body.compliance_level, prod=prod)
        if session.info.get("real_gateway"):
            channels.check_deployable_url(body.base_url)
    except (ChannelRuleError, channels.ChannelError) as exc:
        raise _http(exc) from exc
    await supplier.check_track(
        session,
        body.compliance_level,
        body.base_url,
        body.secret,
        await service_endpoints.configured(session, request.app.state.settings),
        personal=body.personal_connection_id is not None,
    )
    channel = Channel(
        id=uuid.uuid4(),
        name=body.name,
        personal_connection_id=body.personal_connection_id,
        model=body.model,
        model_kind=body.model_kind,
        **body.model_dump(include=set(ChannelLimits.model_fields)),
        compliance_level=body.compliance_level,
        provider=body.provider,
        upstream_model=body.upstream_model,
        base_url=body.base_url,
        weight=body.weight,
        priority=body.priority,
        status=ChannelStatus.ACTIVE,
        created_by=actor.subject,
    )
    try:
        await channels.validate_route(session, channel)
    except ChannelRuleError as exc:
        raise _http(exc) from exc
    if connection and await session.scalar(select(Channel.id).where(Channel.model == body.model)):
        raise HTTPException(409, "模型标识已存在")
    if body.secret is not None:
        channel.secret_version = 1
        channel.secret_kek, channel.secret_sealed = _box(request).seal(channel.id, body.secret)
    session.add(channel)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "channel name already exists") from exc
    if connection and scope:
        from portal_api import price_book
        from portal_api.api.catalog_routes import save_listing

        scope.bindings[channel.model[4:]] = channel
        version = await price_book.latest(session)
        draft = ModelListingIn(
            display_name=channel.upstream_model,
            vendor=connection.name,
            hidden=True,
            capabilities=["chat"],
        )
        await save_listing(session, actor, channel.model, draft)
        await scope.write_release(
            session, actor, channel.model, draft, 1024, version.version if version else 0
        )
    if prod and channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT:
        await supplier.store(session, channel.id, supplier.SupplierControl(gated=True))
    await audit.append(
        session, actor, "channel.create", "channel", str(channel.id), after=channels.state(channel)
    )
    await session.commit()
    return _out(await _project(request, litellm, channel.id))


@router.patch("/channels/{channel_id}", response_model=ChannelOut)
async def update_channel(
    channel_id: uuid.UUID,
    body: ChannelPatch,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> ChannelOut:
    channel = await session.get(Channel, channel_id, with_for_update=True)
    if channel is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "channel not found")
    await _require_manage(request, session, principal, channel.compliance_level)
    if channel.status is ChannelStatus.ARCHIVED:
        raise HTTPException(status.HTTP_409_CONFLICT, "archived channels cannot be changed")
    scope = await internal_models.scope_for(request, session)
    if channel.personal_connection_id:
        if not scope:
            raise HTTPException(403, "未启用内部使用范围")
        scope.check_owner(channel.model[4:], principal.subject)
        await internal_models.authorize_write(request, session, principal)
        await scope.update_channel(session, channel, body, request)
    edits = body.model_fields_set - {"status", "note", "clear_base_url", "binding_revision"}
    binding = await session.get(ReleaseBinding, channel_id, with_for_update=True)
    if body.binding_revision is not None and (
        not binding or binding.revision != body.binding_revision
    ):
        raise HTTPException(409, "部署版本已变更，请刷新后重新设置路由")
    if binding and (edits or body.clear_base_url):
        if edits - {"weight", "priority"} or body.clear_base_url or body.status is not None:
            raise HTTPException(409, "渠道已由模型发布管理，请在发布面板操作")
        if body.binding_revision is None or not (body.note or "").strip():
            raise HTTPException(409, "请刷新部署版本并填写路由调整原因")
        if binding.stage in ("group", "canary"):
            raise HTTPException(409, "请完成测试组和灰度发布或回退后再调整路由")
    if body.base_url is not None and body.clear_base_url:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "base_url and clear_base_url are exclusive"
        )
    before = channels.state(channel)
    if (
        session.info.get("real_gateway")
        and not body.clear_base_url
        and (body.base_url is not None or body.status == "active")
    ):
        try:
            channels.check_deployable_url(
                body.base_url if body.base_url is not None else channel.base_url
            )
        except channels.ChannelError as exc:
            raise _http(exc) from exc
    if body.base_url is not None:
        try:
            channels.check_base_url(
                body.base_url,
                channel.compliance_level,
                prod=request.app.state.settings.env == "prod",
            )
        except channels.ChannelError as exc:
            raise _http(exc) from exc
        channel.base_url = body.base_url
    if body.clear_base_url:
        channel.base_url = None
    if body.clear_base_url or body.base_url is not None:
        if (
            channel.secret_sealed is not None
            and channel.base_url != before["base_url"]
            and request.app.state.settings.env == "prod"
        ):
            raise HTTPException(409, "已配置凭证的生产渠道不能变更端点，请新建独立渠道")
        await supplier.check_track(
            session,
            channel.compliance_level,
            channel.base_url,
            None,
            await service_endpoints.configured(session, request.app.state.settings),
        )
    if body.upstream_model is not None:
        channel.upstream_model = body.upstream_model
    if body.weight is not None:
        channel.weight = body.weight
    if body.priority is not None:
        channel.priority = body.priority
    if body.status is not None:
        channel.status = ChannelStatus(body.status)
    for name in body.model_fields_set.intersection(ChannelLimits.model_fields):
        setattr(channel, name, getattr(body, name))
    if channel.status is not ChannelStatus.DISABLED or body.model_fields_set - {"status", "note"}:
        try:
            await channels.validate_route(session, channel)
        except ChannelRuleError as exc:
            raise _http(exc) from exc
    after = channels.state(channel)
    if after == before:
        return _out(channel)
    if binding and edits:
        binding.revision += 1
        binding.observed = binding.read_at = None
    channel.updated_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "channel.update",
        "channel",
        str(channel.id),
        before=before,
        after=after,
        note=body.note,
    )
    await session.commit()
    return _out(await _project(request, litellm, channel_id))


@router.put("/channels/{channel_id}/secret", response_model=ChannelOut)
async def rotate_secret(
    channel_id: uuid.UUID,
    body: ChannelSecretIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> ChannelOut:
    channel = await session.get(Channel, channel_id, with_for_update=True)
    if channel is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "channel not found")
    await _require_manage(request, session, principal, channel.compliance_level)
    if channel.status is ChannelStatus.ARCHIVED:
        raise HTTPException(status.HTTP_409_CONFLICT, "archived channels cannot be changed")
    if channel.personal_connection_id:
        raise HTTPException(409, "请通过共享连接轮换密钥")
    if await session.get(ReleaseBinding, channel_id):
        raise HTTPException(409, "请通过共享连接轮换密钥")
    if body.expires_at is not None and body.expires_at <= datetime.now(UTC):
        raise HTTPException(422, "渠道凭据到期时间必须在将来")
    await supplier.check_track(
        session,
        channel.compliance_level,
        channel.base_url,
        body.secret,
        await service_endpoints.configured(session, request.app.state.settings),
    )
    had_secret = channel.secret_sealed is not None
    channel.secret_expires_at = body.expires_at
    channel.secret_version += 1
    channel.secret_kek, channel.secret_sealed = _box(request).seal(channel.id, body.secret)
    channel.updated_at = datetime.now(UTC)
    await audit.append(
        session,
        actor,
        "channel.secret_rotate" if had_secret else "channel.secret_set",
        "channel",
        str(channel.id),
        after=channels.state(channel),
    )
    await session.commit()
    return _out(await _project(request, litellm, channel_id))


@router.get("/channels/{channel_id}/health", response_model=ChannelHealthOut)
async def channel_health(
    channel_id: uuid.UUID, request: Request, session: SessionDep, principal: PrincipalDep
) -> ChannelHealthOut:
    await require(request, session, principal, None, "channel", "read")
    channel = await session.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "channel not found")
    scope = await internal_models.scope_for(request, session)
    if channel.personal_connection_id is not None and (
        not scope or not await internal_models.visible(request, session, principal)
    ):
        raise HTTPException(403, "个人套餐无查看权限")
    ch = request.app.state.clickhouse
    if ch is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "usage store unavailable")
    h = await channels.health(ch, channel.name, policy=await channels.health_policy(session))
    return ChannelHealthOut(
        name=channel.name,
        status=h.status,
        min_calls=h.min_calls,
        source=h.source,
        calls=h.calls,
        failed=h.failed,
        window_minutes=h.window_minutes,
    )


@router.put("/departments/{department_id}/experiment-access", response_model=DepartmentOut)
async def set_experiment_access(
    department_id: uuid.UUID,
    body: ExperimentAccessIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    litellm: LiteLLMDep,
) -> Department:
    await require(request, session, principal, department_id, "department", "set_experiment_access")
    department = await session.get(Department, department_id, with_for_update=True)
    if department is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "department not found")
    if department.experiment_access == body.enabled:
        return department
    department.experiment_access = body.enabled
    await audit.append(
        session,
        actor,
        "department.experiment_access",
        "department",
        str(department.id),
        before={"experiment_access": not body.enabled},
        after={"experiment_access": body.enabled},
        note=body.note,
    )
    await session.commit()
    if department.litellm_team_id is not None:
        try:
            await litellm.set_team_models(
                projection.team_id_for(department.id),
                team_groups(experiment=body.enabled),
            )
        except LiteLLMAdminError as exc:
            # 门户状态已生效；project-channels 任务会把 team 白名单改回门户状态
            raise token_issue.upstream_error(exc) from exc
    return department
