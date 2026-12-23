"""渠道的共享凭证、配额分配与受控版本发布。"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from gw_contracts.litellm_admin import LiteLLMAdminError
from gw_domain.catalog import ComplianceLevel
from gw_domain.price_book import PriceBook
from portal_api import (
    audit,
    channels,
    internal_models,
    model_trial,
    personal_endpoint,
    price_book,
    service_endpoints,
    supplier,
)
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.models import (
    Channel,
    ChannelStatus,
    CustomerOrg,
    CustomerOrgStatus,
    Department,
    DepartmentStatus,
)
from portal_api.release_models import ProviderConnection, QuotaPool, ReleaseBinding, ReleaseContract
from portal_api.settings import HostedArtifact, match_hosted


class ReleaseRoute(APIRoute):
    def get_route_handler(self) -> Any:
        handler = super().get_route_handler()

        async def redact(request: Request) -> Any:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # 缺字段时 FastAPI 默认把整个输入（包括密钥）放进 422 响应。
                raise HTTPException(422, "发布参数错误，请检查必填项、名称格式和数值范围") from exc

        return redact


router = APIRouter(prefix="/model-releases", route_class=ReleaseRoute)
Name = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[\w.-]+$")]
ModelName = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[a-zA-Z0-9][\w.:/-]*$")]


class ReleaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConnectionIn(ReleaseInput):
    expires_at: AwareDatetime | None = None
    name: Name
    channel_id: uuid.UUID | None = None
    personal_endpoint: str | None = Field(default=None, max_length=500)
    secret: SecretStr


class RotationIn(ReleaseInput):
    expires_at: AwareDatetime | None = None
    revision: int
    secret: SecretStr


class Allocation(ReleaseInput):
    rpm: int = Field(ge=1, le=10_000_000, strict=True)
    tpm: int = Field(ge=1, le=2_000_000_000, strict=True)


class PoolIn(Allocation):
    name: Name
    connection_id: uuid.UUID


class BindIn(Allocation):
    channel_id: uuid.UUID
    pool_id: uuid.UUID
    contract: Name
    unit: Literal["tokens", "request", "image", "second"]


class TrialIn(ReleaseInput):
    revision: int
    candidate: ModelName


class StageIn(ReleaseInput):
    revision: int
    action: Literal["group", "canary", "live", "rollback", "retry", "verify"]
    candidate: ModelName | None = None
    group_id: uuid.UUID | None = None
    percent: int = Field(default=5, ge=1, le=10, strict=True)


class ConnectionOut(BaseModel, from_attributes=True):
    expires_at: datetime | None = None
    id: uuid.UUID
    name: str
    provider: str
    base_url: str
    compliance_level: str
    revision: int


class PoolOut(PoolIn, from_attributes=True):
    id: uuid.UUID


class ContractOut(BaseModel, from_attributes=True):
    name: str
    kind: str
    dimensions: int | None
    max_documents: int | None
    unit: str


class ObservedOut(BaseModel):
    revision: int | None
    mismatch: list[str]


class BindingOut(BaseModel, from_attributes=True):
    channel_id: uuid.UUID
    connection_id: uuid.UUID
    pool_id: uuid.UUID
    contract: str
    revision: int
    price_version: int | None
    stage: str
    previous_model: str | None
    candidate: str | None
    test_group: str | None
    percent: int
    trial: model_trial.TrialResult | None
    observed: ObservedOut | None
    read_at: datetime | None


class ReleaseCatalog(BaseModel):
    local_artifact: HostedArtifact | None = None
    local_artifacts: tuple[HostedArtifact, ...] = ()
    connections: list[ConnectionOut]
    pools: list[PoolOut]
    contracts: list[ContractOut]
    bindings: list[BindingOut]


async def _access(
    request: Request, session: SessionDep, principal: PrincipalDep, *, read: bool = False
) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "channel", "read" if read else "manage")


async def _scope(
    request: Request, session: SessionDep, principal: PrincipalDep, level: str
) -> None:
    if level == ComplianceLevel.INTERNAL_EXPERIMENT:
        await require(request, session, principal, None, "channel", "manage_experiment")


def _box(request: Request) -> channels.SecretBox:
    box: channels.SecretBox | None = request.app.state.channel_box
    if not box:
        raise HTTPException(503, "未配置渠道凭证加密密钥")
    return box


def _secret(value: SecretStr) -> str:
    secret = value.get_secret_value()
    if (
        not 1 <= len(secret) <= 4096
        or not secret.isascii()
        or not secret.isprintable()
        or secret.strip() != secret
    ):
        raise HTTPException(422, "无效的供应商密钥")
    return secret


async def _save(
    session: SessionDep,
    actor: ActorDep,
    action: str,
    resource: str,
    after: dict[str, Any],
    before: dict[str, Any] | None = None,
) -> None:
    try:
        await audit.append(
            session,
            actor,
            "release." + action,
            "model_release",
            resource,
            before=before,
            after=after,
        )
        await session.commit()
    except IntegrityError as exc:
        raise HTTPException(409, "名称或渠道已被占用，请刷新后重试") from exc


async def _channel(
    request: Request, session: SessionDep, principal: PrincipalDep, channel_id: uuid.UUID
) -> Channel:
    row = await session.get(Channel, channel_id, with_for_update=True)
    if not row:
        raise HTTPException(404, "渠道不存在")
    if row.personal_connection_id is not None:
        raise HTTPException(409, "个人模型请通过内部上架流程管理")
    await _scope(request, session, principal, row.compliance_level)
    if row.status != ChannelStatus.ACTIVE:
        raise HTTPException(409, "请先启用渠道")
    return row


async def _connection(
    request: Request, session: SessionDep, principal: PrincipalDep, key: uuid.UUID
) -> ProviderConnection:
    row = await session.get(ProviderConnection, key, with_for_update=True)
    if not row:
        raise HTTPException(404, "连接不存在")
    await _scope(request, session, principal, row.compliance_level)
    if row.personal_owner:
        await internal_models.authorize_write(request, session, principal)
        if row.personal_owner != principal.subject:
            raise HTTPException(403, "仅限连接持有人")
    return row


async def _project(
    request: Request, admin: LiteLLMDep, channel_id: uuid.UUID, verify: bool = False
) -> str | None:
    return await channels.project(
        request.app.state.sessionmaker,
        admin,
        request.app.state.channel_box,
        channel_id,
        verify_only=verify,
    )


@router.get("")
async def catalog(request: Request, session: SessionDep, principal: PrincipalDep) -> ReleaseCatalog:
    await _access(request, session, principal, read=True)
    local = session.info.get("local_artifacts", ())
    return ReleaseCatalog(
        local_artifact=local[0] if local else None,
        local_artifacts=local,
        connections=[
            ConnectionOut.model_validate(row)
            for row in await session.scalars(
                select(ProviderConnection)
                .where(ProviderConnection.personal_owner.is_(None))
                .order_by(ProviderConnection.name)
            )
        ],
        pools=[
            PoolOut.model_validate(row)
            for row in await session.scalars(select(QuotaPool).order_by(QuotaPool.name))
        ],
        contracts=[
            ContractOut.model_validate(row)
            for row in await session.scalars(select(ReleaseContract))
        ],
        bindings=[
            BindingOut.model_validate(row) for row in await session.scalars(select(ReleaseBinding))
        ],
    )


@router.post("/connections", status_code=201)
async def create_connection(
    body: ConnectionIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> ConnectionOut:
    await _access(request, session, principal)
    owner = None
    if body.personal_endpoint is not None:
        await internal_models.authorize_write(request, session, principal)
        await _scope(request, session, principal, ComplianceLevel.INTERNAL_EXPERIMENT)
        scope = await internal_models.scope_for(request, session)
        base_url = body.personal_endpoint.rstrip("/")
        if body.channel_id or not scope:
            raise HTTPException(422, "请独立新增内部套餐连接")
        try:
            personal_endpoint.hostname(base_url)
        except ValueError as exc:
            raise HTTPException(
                422, "请填写公网 HTTPS 根地址，不含端口、参数或 /chat/completions"
            ) from exc
        provider = "openai_compatible"
        level = ComplianceLevel.INTERNAL_EXPERIMENT
        owner = principal.subject
    else:
        if not body.channel_id:
            raise HTTPException(422, "请选择渠道")
        channel = await _channel(request, session, principal, body.channel_id)
        if not channel.base_url or channel.provider.value not in (
            "openai",
            "openai_compatible",
            "hosted_vllm",
            "deepseek",
        ):
            raise HTTPException(422, "受控试跑需要配置 OpenAI 兼容或 vLLM 连接地址")
        base_url = channel.base_url
        provider = channel.provider.value
        level = channel.compliance_level
    key = uuid.uuid4()
    await supplier.check_track(
        session,
        level,
        base_url,
        _secret(body.secret),
        await service_endpoints.configured(session, request.app.state.settings),
        personal=owner is not None,
    )
    kek, sealed = _box(request).seal(key, _secret(body.secret))
    if body.expires_at and body.expires_at <= datetime.now(UTC):
        raise HTTPException(422, "凭证有效期必须晚于当前时间")
    row = ProviderConnection(
        expires_at=body.expires_at,
        id=key,
        name=body.name,
        provider=provider,
        base_url=base_url,
        personal_owner=owner,
        compliance_level=level.value,
        revision=1,
        secret_kek=kek,
        secret_sealed=sealed,
    )
    session.add(row)
    result = ConnectionOut.model_validate(row)
    await _save(session, actor, "connect", str(key), result.model_dump(mode="json"))
    return result


@router.post("/pools", status_code=201)
async def create_pool(
    body: PoolIn, request: Request, session: SessionDep, principal: PrincipalDep, actor: ActorDep
) -> PoolOut:
    await _access(request, session, principal)
    if (await _connection(request, session, principal, body.connection_id)).personal_owner:
        raise HTTPException(409, "个人连接不参加公共额度分配")
    row = QuotaPool(id=uuid.uuid4(), **body.model_dump())
    session.add(row)
    result = PoolOut.model_validate(row)
    await _save(session, actor, "pool", str(row.id), result.model_dump(mode="json"))
    return result


class ProjectionOut(BaseModel):
    channels: list[str]
    failures: dict[str, str]


@router.put("/connections/{connection_id}")
async def rotate(
    connection_id: uuid.UUID,
    body: RotationIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> ProjectionOut:
    await _access(request, session, principal)
    connection = await _connection(request, session, principal, connection_id)
    if connection.personal_owner:
        scope = await internal_models.scope_for(request, session)
        if not scope or scope.lock.locked():
            raise HTTPException(409, "请等待当前调用完成")
        await scope.guard(session, request)
    if connection.revision != body.revision:
        raise HTTPException(409, "连接版本已变更，请刷新")
    box = _box(request)
    secret = _secret(body.secret)
    if body.expires_at and body.expires_at <= datetime.now(UTC):
        raise HTTPException(422, "凭证有效期必须晚于当前时间")
    await supplier.check_track(
        session,
        connection.compliance_level,
        connection.base_url,
        secret,
        await service_endpoints.configured(session, request.app.state.settings),
        personal=connection.personal_owner is not None,
    )
    connection.secret_kek, connection.secret_sealed = box.seal(connection.id, secret)
    connection.expires_at = body.expires_at
    connection.revision += 1
    affected = {}
    pairs = await session.execute(
        select(Channel, ReleaseBinding)
        .join(ReleaseBinding)
        .where(
            ReleaseBinding.connection_id == connection_id, Channel.status != ChannelStatus.ARCHIVED
        )
        .order_by(Channel.id)
        .with_for_update()
    )
    for channel, binding in pairs:
        channel.secret_kek, channel.secret_sealed = box.seal(channel.id, secret)
        channel.secret_version += 1
        channel.secret_expires_at = body.expires_at
        channel.updated_at = datetime.now(UTC)
        binding.revision += 1
        binding.trial = binding.observed = None
        affected[channel.name] = channel.id
    await _save(
        session,
        actor,
        "rotate",
        str(connection_id),
        {
            "revision": connection.revision,
            "channels": list(affected),
            "expires_at": body.expires_at,
        },
        {"revision": body.revision},
    )
    failures = {}
    for name, key in affected.items():
        if error := await _project(request, admin, key):
            failures[name] = error
    return ProjectionOut(channels=list(affected), failures=failures)


async def _contract(session: SessionDep, c: Channel, name: str, unit: str) -> None:
    row = await price_book.latest(session)
    if row:
        book = PriceBook.parse(row.content)
        rule = book.sell_rule(c.model, "standard") or book.cost_rule(c.name)
        if rule and (unit == "request") != (rule.per_request > 0):
            raise HTTPException(
                422, "契约与当前价目不符。请选择匹配的计费单位，按次收费需使用含按次费用的契约"
            )
    if c.model_kind.mode == "embedding" and not c.dimensions:
        raise HTTPException(422, "向量试跑需要固定维度")
    if c.model_kind.mode == "rerank" and ((c.max_documents or 0) < 2 or unit != "request"):
        raise HTTPException(422, "重排需要按次计费，文档数上限至少为 2")
    required = {"image_generation": "image", "audio_transcription": "second"}.get(c.model_kind.mode)
    if (required and unit != required) or (not required and unit in ("image", "second")):
        raise HTTPException(422, "渠道计价单位与模型协议不匹配")
    contract = await session.get(ReleaseContract, name)
    spec = ContractOut(
        name=name,
        kind=c.model_kind.value,
        dimensions=c.dimensions,
        max_documents=c.max_documents,
        unit=unit,
    )
    if contract and ContractOut.model_validate(contract) != spec:
        raise HTTPException(409, "同名契约的类型、维度、文档数或计费单位不匹配")
    if not contract:
        session.add(ReleaseContract(**spec.model_dump()))
        try:
            await session.flush()
        except IntegrityError as exc:
            raise HTTPException(409, "契约已变更，请刷新") from exc


@router.post("/bindings")
async def bind(
    body: BindIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> ProjectionOut:
    await _access(request, session, principal)
    pool = await session.get(QuotaPool, body.pool_id, with_for_update=True)
    if not pool:
        raise HTTPException(404, "配额池不存在")
    connection = await _connection(request, session, principal, pool.connection_id)
    c = await _channel(request, session, principal, body.channel_id)
    if (connection.provider, connection.base_url, connection.compliance_level) != (
        c.provider,
        c.base_url,
        c.compliance_level,
    ):
        raise HTTPException(422, "连接地址、供应商和合规等级必须与渠道一致")
    if await session.get(ReleaseBinding, c.id):
        raise HTTPException(409, "渠道已绑定")
    rpm, tpm = (
        await session.execute(
            select(func.sum(Channel.rpm), func.sum(Channel.tpm))
            .join(ReleaseBinding)
            .where(ReleaseBinding.pool_id == pool.id, Channel.status != ChannelStatus.ARCHIVED)
        )
    ).one()
    if (rpm or 0) + body.rpm > pool.rpm or (tpm or 0) + body.tpm > pool.tpm:
        raise HTTPException(409, "分配量超过配额池剩余容量")
    await _contract(session, c, body.contract, body.unit)
    box = _box(request)
    try:
        secret = box.open(connection)
    except channels.ChannelError as exc:
        raise HTTPException(503, "连接密钥不可用") from exc
    assert secret
    c.secret_kek, c.secret_sealed = box.seal(c.id, secret)
    c.secret_version += 1
    if connection.expires_at and connection.expires_at <= datetime.now(UTC):
        raise HTTPException(409, "连接密钥已过期，请先轮换")
    c.secret_expires_at = connection.expires_at
    c.rpm, c.tpm = body.rpm, body.tpm
    c.updated_at = datetime.now(UTC)
    session.add(
        ReleaseBinding(
            channel_id=c.id, connection_id=connection.id, pool_id=pool.id, contract=body.contract
        )
    )
    await _save(
        session,
        actor,
        "bind",
        str(c.id),
        body.model_dump(mode="json") | {"connection_id": str(connection.id)},
    )
    error = await _project(request, admin, c.id)
    return ProjectionOut(channels=[c.name], failures={c.name: error} if error else {})


async def _binding(session: SessionDep, channel: Channel, revision: int) -> ReleaseBinding:
    binding = await session.get(ReleaseBinding, channel.id, with_for_update=True)
    if not binding or binding.revision != revision:
        raise HTTPException(409, "部署版本已变更，请刷新")
    return binding


class ChangeContract(ReleaseInput):
    revision: int
    contract: Name
    unit: Literal["tokens", "request", "image", "second"]


@router.put("/bindings/{channel_id}/contract")
async def correct_contract(
    channel_id: uuid.UUID,
    body: ChangeContract,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> ProjectionOut:
    """只修正试跑前的绑定，不修改共享契约、凭证和配额。"""
    await _access(request, session, principal)
    c = await _channel(request, session, principal, channel_id)
    binding = await _binding(session, c, body.revision)
    if binding.stage != "stable" or (binding.trial and binding.trial.get("ok")):
        raise HTTPException(409, "仅未通过初次试跑的渠道可修正契约")
    if body.contract == binding.contract:
        raise HTTPException(409, "请使用不同的契约名，已有契约不可原地修改")
    await _contract(session, c, body.contract, body.unit)
    before = {"contract": binding.contract, "revision": binding.revision}
    binding.contract = body.contract
    binding.revision += 1
    binding.observed = binding.read_at = binding.trial = None
    c.updated_at = datetime.now(UTC)
    await _save(
        session,
        actor,
        "correct_contract",
        str(c.id),
        {"contract": body.contract, "unit": body.unit, "revision": binding.revision},
        before,
    )
    error = await _project(request, admin, c.id)
    return ProjectionOut(channels=[c.name], failures={c.name: error} if error else {})


@router.post("/bindings/{channel_id}/trial")
async def trial(
    channel_id: uuid.UUID,
    body: TrialIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> model_trial.TrialResult:
    await _access(request, session, principal)
    c = await _channel(request, session, principal, channel_id)
    b = await _binding(session, c, body.revision)
    if c.secret_expires_at and c.secret_expires_at <= datetime.now(UTC):
        raise HTTPException(409, "连接密钥已过期，请先轮换")
    if b.stage in ("group", "canary") and b.candidate != body.candidate:
        raise HTTPException(409, "放量中只能复测当前候选版本，请先回退")
    row = await price_book.latest(session)
    if not row:
        raise HTTPException(409, "请先发布价目表")
    book = PriceBook.parse(row.content)
    if c.name in book.channels and book.channels[c.name].model != c.model:
        raise HTTPException(422, "渠道成本对应的模型别名不符")
    rule = book.sell_rule(c.model, "standard") or book.cost_rule(c.name)
    contract = await session.get(ReleaseContract, b.contract)
    if not rule or not contract:
        raise HTTPException(422, "缺少模型价格或契约")
    if (contract.unit == "request") != (rule.per_request > 0):
        raise HTTPException(422, "契约计费单位与价目表不符")
    try:
        secret = _box(request).open(c)
    except channels.ChannelError as exc:
        raise HTTPException(503, "连接密钥不可用") from exc
    assert secret
    result = await model_trial.run_trial(
        c,
        body.candidate,
        secret,
        rule,
        getattr(request.app.state, "model_trial_transport", None),
        approved=await service_endpoints.bound(session, c.id, "trial"),
        local_artifact=match_hosted(
            session.info.get("local_artifacts", ()), c.base_url, body.candidate
        ),
    )
    b.trial = result.model_dump(mode="json")
    b.candidate = body.candidate
    b.price_version = row.version
    await _save(
        session,
        actor,
        "trial",
        str(c.id),
        {"candidate": body.candidate, "price_version": row.version, "result": b.trial},
    )
    return result


async def _group(request: Request, session: SessionDep, c: Channel, key: uuid.UUID | None) -> str:
    if key:
        if request.app.state.settings.internal_control_enabled:
            dept = await session.get(Department, key)
            if (
                dept
                and dept.status == DepartmentStatus.ACTIVE
                and (
                    c.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT
                    or dept.experiment_access
                )
            ):
                return f"department:{key}"
        if c.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT:
            org = await session.get(CustomerOrg, key)
            if org and org.status == CustomerOrgStatus.ACTIVE:
                return f"customer_org:{key}"
    raise HTTPException(422, "请选择已启用且符合渠道合规等级的测试部门或客户组织")


@router.post("/bindings/{channel_id}/stage")
async def stage(
    channel_id: uuid.UUID,
    body: StageIn,
    request: Request,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
    admin: LiteLLMDep,
) -> ProjectionOut:
    await _access(request, session, principal)
    c = await _channel(request, session, principal, channel_id)
    b = await _binding(session, c, body.revision)
    before = BindingOut.model_validate(b).model_dump(mode="json") | {"model": c.upstream_model}
    action = body.action
    control = await supplier.load(session, c.id)
    if action == "rollback":
        if b.stage not in ("group", "canary", "live") or not b.previous_model:
            raise HTTPException(409, "没有可回退的版本")
        if b.stage == "live" and control.gated and control.admitted:
            control.admitted = control.admitted.get("previous")
            await supplier.store(session, c.id, control)
        c.upstream_model = b.previous_model
        b.stage, b.percent, b.test_group = "rollback", 0, None
        b.trial = None
    elif action in ("group", "canary", "live"):
        proof = None
        if control.gated:
            if reason := await supplier.block_reason(session, c, control):
                raise HTTPException(409, reason)
            if body.candidate:
                proof = await supplier.variant(session, c, b, body.candidate)
            if not proof:
                raise HTTPException(409, "请在同一连接下以相同契约完成候选版本渠道准入")
        await price_book.lock_tiers(session, publishing=False)
        latest = await price_book.latest(session)
        if not latest or latest.version != b.price_version:
            raise HTTPException(409, "价目已更新，请重新试跑")
        if not b.trial or not b.trial["ok"] or b.candidate != body.candidate or not b.candidate:
            raise HTTPException(409, "请先通过该版本的试跑")
        if (
            request.app.state.settings.env == "prod" or session.info.get("real_gateway")
        ) and b.trial.get("simulated") is not False:
            raise HTTPException(409, "请在当前环境完成真实试跑")
        if datetime.now(UTC) - datetime.fromisoformat(b.trial["checked_at"]) > timedelta(
            minutes=30
        ):
            raise HTTPException(409, "试跑超过 30 分钟，请重新试跑")
        if (
            c.projection_error
            or not b.observed
            or b.observed["revision"] != b.revision
            or b.observed["mismatch"]
        ):
            raise HTTPException(409, "上次同步未通过回读，请重试或回退")
        # 上次回读之后运维人员可能改过远端部署，放量前再次核对当前版本。
        expected = channels.desired_deployment(
            c, None, PriceBook.parse(latest.content).cost_rule(c.name)
        )
        supplier.apply(c, await supplier.load(session, c.id), expected)
        await channels.release_deployment(session, c, b, expected)
        try:
            await channels.readback(admin, expected, b)
        except (
            channels.ChannelError,
            LiteLLMAdminError,
            ValueError,
            TypeError,
            AttributeError,
        ) as exc:
            failure = "放量前回读失败，请重新同步或回退"
            c.projection_error = failure
            if (
                not isinstance(exc, channels.ChannelError)
                or not b.observed
                or not b.observed["mismatch"]
            ):
                b.observed = b.read_at = None
            await _save(
                session,
                actor,
                "precheck_failed",
                str(c.id),
                {"error": failure, "revision": b.revision},
            )
            return ProjectionOut(channels=[c.name], failures={c.name: failure})
        if action == "group" and b.stage in ("stable", "live", "rollback"):
            if b.candidate == c.upstream_model:
                raise HTTPException(422, "候选版本与当前相同")
            b.previous_model = c.upstream_model
            b.test_group = await _group(request, session, c, body.group_id)
        elif action == "canary" and b.stage == "group":
            b.percent = body.percent
        elif action == "live" and b.stage == "canary":
            if proof and control.admitted:
                prior = {k: v for k, v in control.admitted.items() if k != "previous"}
                control.admitted = proof | {"previous": prior}
                await supplier.store(session, c.id, control)
            c.upstream_model = b.candidate
            b.percent, b.test_group = 0, None
        else:
            raise HTTPException(409, "请按测试组、小流量、全量顺序发布")
        b.stage = action
    if action not in ("retry", "verify"):
        b.revision += 1
        b.observed = b.read_at = None
        c.updated_at = datetime.now(UTC)
    after = BindingOut.model_validate(b).model_dump(mode="json") | {"model": c.upstream_model}
    await _save(session, actor, action, str(c.id), after, before)
    error = await _project(request, admin, c.id, action == "verify")
    return ProjectionOut(channels=[c.name], failures={c.name: error} if error else {})
