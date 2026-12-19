"""令牌级配额由网关执行，门户保留所有者、业务额度、生命周期与变更审计。"""

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.access_policy import AccessPolicy
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.catalog import ComplianceLevel
from portal_api import audit, token_issue
from portal_api.api.deps import (
    INTERNAL_CONTROL,
    ActorDep,
    LiteLLMDep,
    PrincipalDep,
    SessionDep,
    require,
)
from portal_api.api.gateway_routes import access
from portal_api.api.schemas import IssuedTokenOut, TokenIn, TokenOut
from portal_api.gateway_resources import remote_call
from portal_api.key_rules import approved_rules
from portal_api.models import (
    ApiToken,
    Channel,
    ChannelStatus,
    Department,
    DepartmentStatus,
    Project,
    TokenStatus,
)
from portal_api.projection import key_metadata

router = APIRouter(prefix="/api/v1/gateway/keys")


class KeyChoice(BaseModel):
    id: uuid.UUID
    title: str
    scope: str
    models: list[str]
    expires_at: datetime | None


class KeyDirectory(BaseModel):
    tokens: list[KeyChoice]
    projects: dict[str, str]
    models: list[str]
    more: bool


class PolicyValues(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    rpm: int | None = Field(default=None, ge=0, le=10000000)
    tpm: int | None = Field(default=None, ge=0, le=2000000000)
    parallel: int | None = Field(default=None, ge=0, le=100000)
    daily: float | None = Field(default=None, gt=0, le=1e8)
    temp: float | None = Field(default=None, gt=0, le=1e7)
    hours: int | None = Field(default=None, gt=0, le=168)
    blocked: bool = False
    aliases: dict[str, str] = Field(default_factory=dict, max_length=50)
    tags: list[str] = Field(default_factory=list, max_length=20)
    access: AccessPolicy = Field(default_factory=AccessPolicy)


class GatewayKeyInfo(BaseModel):
    _policy: dict[str, Any] = PrivateAttr(default_factory=dict)
    revision: str
    values: PolicyValues
    spend: float
    temp_amount: float | None
    temp_until: str | None
    duration: str | None
    ceiling: float | None


class SetPolicy(BaseModel):
    values: PolicyValues
    revision: str
    note: str = Field(min_length=1, max_length=200, pattern=r"\S")


@router.get("")
async def directory(
    request: Request,
    actor: ActorDep,
    session: SessionDep,
    principal: PrincipalDep,
    q: str = Query("", max_length=100),
    offset: int = Query(0, ge=0),
) -> KeyDirectory:
    await access(request, session, principal)
    internal = request.app.state.settings.internal_control_enabled
    stmt = select(ApiToken).where(
        ApiToken.status == TokenStatus.ACTIVE,
        or_(
            ApiToken.alias.contains(q.strip(), autoescape=True),
            ApiToken.portal_policy["tags"].contains([q.strip()]),
        ),
    )
    if not internal:
        stmt = stmt.where(ApiToken.department_id.is_(None))
    tokens = list(
        await session.scalars(
            stmt.order_by(ApiToken.created_at.desc(), ApiToken.id).offset(offset).limit(101)
        )
    )
    projects = {}
    if internal:
        entries = await session.execute(
            select(Project.id, Department.name, Project.name)
            .join(Department)
            .where(Department.status == DepartmentStatus.ACTIVE)
            .order_by(Department.name, Project.name)
        )
        projects = {str(i): dept + " / " + name for i, dept, name in entries}
    models = list(
        await session.scalars(
            select(Channel.model)
            .where(
                Channel.status == ChannelStatus.ACTIVE,
                Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
            )
            .distinct()
            .order_by(Channel.model)
        )
    )
    await audit.append(
        session, actor, "key_policy.list", "keys", "active", after={"offset": offset}
    )
    await session.commit()
    return KeyDirectory(
        tokens=[
            KeyChoice(
                id=t.id,
                title=t.alias,
                models=t.models,
                expires_at=t.expires_at,
                scope="客户" if t.customer_org_id else "员工" if t.employee_id else "项目服务账号",
            )
            for t in tokens[:100]
        ],
        projects=projects,
        models=models,
        more=len(tokens) > 100,
    )


@router.post("/service", dependencies=INTERNAL_CONTROL, status_code=201)
async def service(
    body: TokenIn,
    request: Request,
    response: Response,
    session: SessionDep,
    actor: ActorDep,
    principal: PrincipalDep,
    admin: LiteLLMDep,
) -> IssuedTokenOut:
    await access(request, session, principal, write=True)
    project = await session.get(Project, body.project_id) if body.project_id else None
    if not project or body.employee_id or not body.expires_at or not body.models:
        raise HTTPException(422, "必须指定项目、有效期及至少一个对外模型，不绑定个人")
    if not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9._-]{2,63}", body.alias
    ) or body.expires_at > datetime.now(UTC) + timedelta(days=366):
        raise HTTPException(422, "服务名需为字母开头的 3 至 64 位标识，有效期不超过 366 天")
    await require(request, session, principal, project.department_id, "token", "manage")
    dept = await session.get(Department, project.department_id, with_for_update=True)
    available = await session.scalars(
        select(Channel.model).where(
            Channel.model.in_(body.models),
            Channel.status == ChannelStatus.ACTIVE,
            Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
        )
    )
    if not dept or dept.status != DepartmentStatus.ACTIVE or set(body.models) - set(available):
        raise HTTPException(422, "部门或所选对外模型不可用")
    if await session.scalar(
        select(ApiToken.id).where(
            ApiToken.project_id == project.id,
            ApiToken.alias == body.alias,
            ApiToken.status.in_([TokenStatus.PENDING, TokenStatus.ACTIVE]),
        )
    ):
        raise HTTPException(409, "项目下已存在同名令牌")
    token = ApiToken(
        id=uuid.uuid4(),
        department_id=dept.id,
        project_id=project.id,
        alias=body.alias,
        models=body.models,
        allowed_cidrs=body.allowed_cidrs,
        expires_at=body.expires_at,
    )
    issued = await token_issue.issue(session, admin, actor, token)
    response.headers["Cache-Control"] = "no-store"
    return IssuedTokenOut(
        **TokenOut.model_validate(issued.token).model_dump(), key=issued.plaintext
    )


async def _token(
    request: Request, session: SessionDep, principal: PrincipalDep, uid: uuid.UUID, write: bool
) -> ApiToken:
    await access(request, session, principal, write=write)
    token = await session.get(ApiToken, uid, with_for_update=write)
    if (
        not token
        or not token.litellm_key_hash
        or token.status != TokenStatus.ACTIVE
        or (token.department_id and not request.app.state.settings.internal_control_enabled)
    ):
        raise HTTPException(404, "未找到有效的令牌")
    return token


async def _read(admin: LiteLLMDep, token: ApiToken) -> GatewayKeyInfo:
    data = await remote_call(
        admin, "GET", "/key/list", params={"return_full_object": "true", "key_alias": str(token.id)}
    )
    raw = next(
        (
            r
            for r in data.get("keys", [])
            if isinstance(r, dict)
            and r.get("key_alias") == str(token.id)
            and r.get("token") == token.litellm_key_hash
        ),
        None,
    )
    if not raw:
        raise HTTPException(409, "未找到匹配的网关令牌，请核对投影")
    policy = (raw.get("metadata") or {}).get("portal_policy") or {}
    duration = raw.get("budget_duration")
    if "until" in policy and (duration != "1d" or raw.get("max_budget") != policy["ceiling"]):
        raise HTTPException(409, "临时增额与网关额度不符，请核对手工变更")
    result = GatewayKeyInfo(
        values=PolicyValues(
            rpm=raw.get("rpm_limit"),
            tpm=raw.get("tpm_limit"),
            parallel=raw.get("max_parallel_requests"),
            blocked=bool(raw.get("blocked")),
            daily=policy.get("base", raw.get("max_budget"))
            if duration == "1d" and raw.get("max_budget")
            else None,
            aliases=raw.get("aliases") or {},
            tags=policy.get("tags") or [],
            access=AccessPolicy.model_validate(policy.get("access", {})),
        ),
        temp_amount=policy.get("amount"),
        temp_until=policy.get("until"),
        spend=raw.get("spend") or 0,
        ceiling=raw.get("max_budget"),
        duration=duration,
        revision="",
    )
    result._policy = policy
    result.revision = hashlib.sha256(
        json.dumps(result.model_dump(exclude={"spend"}), sort_keys=True).encode()
    ).hexdigest()
    return result


@router.get("/{uid}")
async def info(
    uid: uuid.UUID,
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    principal: PrincipalDep,
    admin: LiteLLMDep,
) -> GatewayKeyInfo:
    token = await _token(request, session, principal, uid, False)
    result = await _read(admin, token)
    await audit.append(session, actor, "key_policy.read", "api_token", str(uid))
    await session.commit()
    return result


@router.put("/{uid}")
async def save(
    uid: uuid.UUID,
    body: SetPolicy,
    request: Request,
    session: SessionDep,
    actor: ActorDep,
    principal: PrincipalDep,
    admin: LiteLLMDep,
) -> GatewayKeyInfo:
    token = await _token(request, session, principal, uid, True)
    prev = await _read(admin, token)
    if (token.portal_policy or {}).get("pending"):
        raise HTTPException(409, "上次回执待核对，请等待对账任务")
    if prev.revision != body.revision:
        raise HTTPException(409, "网关配置已经改变，请重新读取")
    v = body.values
    if token.expires_at and token.expires_at <= datetime.now(UTC):
        raise HTTPException(409, "令牌已过期")
    fields: dict[str, Any] = {"key": token.litellm_key_hash}
    for k, remote in (
        ("rpm", "rpm_limit"),
        ("tpm", "tpm_limit"),
        ("parallel", "max_parallel_requests"),
        ("aliases", "aliases"),
        ("blocked", "blocked"),
    ):
        value = getattr(v, k)
        if value != getattr(prev.values, k):
            if value is None:
                raise HTTPException(422, "不能通过清空限额解除限制")
            fields[remote] = value
    (await approved_rules(session)).verify_changes(fields)
    if any(not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", x) for x in [*v.aliases, *v.tags]):
        raise HTTPException(422, "别名和标签仅允许字母、数字、点、横线与下划线")
    if "aliases" in fields and v.aliases:
        public = set(
            await session.scalars(
                select(Channel.model).where(
                    Channel.status == ChannelStatus.ACTIVE,
                    Channel.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT,
                )
            )
        )
        if (
            token.customer_org_id
            or not token.models
            or set(v.aliases.values()) - public.intersection(token.models)
        ):
            raise HTTPException(422, "别名只允许指向部门令牌白名单中的非实验模型")
    policy = dict(prev._policy)
    if "access" not in v.model_fields_set:
        v.access = prev.values.access
    if v.access != prev.values.access:
        policy["access"] = v.access.model_dump(mode="json")
    if v.tags != prev.values.tags:
        policy["tags"] = v.tags
    if v.daily != prev.values.daily or v.temp is not None or v.hours is not None:
        if prev.temp_until or policy.get("until"):
            raise HTTPException(409, "临时额度尚未回收，不能叠加变更")
        if token.customer_org_id or not v.daily or (prev.duration not in (None, "1d")):
            raise HTTPException(422, "客户熔断额度与其他周期预算不可在此变更")
        if v.daily != prev.values.daily:
            fields.update(max_budget=v.daily, budget_duration="1d")
        if v.temp is not None or v.hours is not None:
            if not v.temp or not v.hours:
                raise HTTPException(422, "请同时填写临时增额和时长")
            until = datetime.now(UTC) + timedelta(hours=v.hours)
            policy.update(
                amount=v.temp, until=until.isoformat(), base=v.daily, ceiling=v.daily + v.temp
            )
            fields["max_budget"] = policy["ceiling"]
    if policy != prev._policy:
        token.portal_policy = policy
        fields["metadata"] = key_metadata(token)
    try:
        if len(fields) > 1:
            await remote_call(admin, "POST", "/key/update", json=fields)
        actual = await _read(admin, token)
    except HTTPException:
        if "metadata" in fields:
            # 回执丢失后由对账任务回读网关。核对前禁止其他入口覆盖 metadata。
            token.portal_policy = prev._policy | {"pending": True}
        await audit.append(
            session, actor, "key_policy.uncertain", "api_token", str(uid), note=body.note
        )
        await session.commit()
        raise
    token.portal_policy = actual._policy
    matches = actual.values.model_dump(exclude={"temp", "hours"}) == v.model_dump(
        exclude={"temp", "hours"}
    ) and (not v.temp or actual.temp_amount == v.temp)
    await audit.append(
        session,
        actor,
        "key_policy.update" if matches else "key_policy.drift",
        "api_token",
        str(uid),
        before=prev.model_dump(exclude={"spend"}),
        after=actual.model_dump(exclude={"spend"}),
        note=body.note,
    )
    await session.commit()
    if not matches:
        raise HTTPException(409, "网关回读与提交值不同，请重新读取并核对")
    return actual


async def reconcile_grants(
    sessions: async_sessionmaker[AsyncSession], admin: LiteLLMAdmin, now: datetime | None = None
) -> int:
    """对账任务按实际状态恢复普通日限额。重复执行不会叠加额度或重置预算周期。"""
    actor = audit.Actor(subject="system:key-policy", realm="system")
    cutoff = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
    async with sessions() as session:
        due = list(
            await session.scalars(
                select(ApiToken.id).where(
                    ApiToken.status == TokenStatus.ACTIVE,
                    or_(
                        ApiToken.portal_policy["until"].astext <= cutoff,
                        ApiToken.portal_policy["pending"].as_boolean().is_(True),
                    ),
                )
            )
        )
    failed = 0
    for uid in due:
        async with sessions() as session, session.begin():
            token = await session.get(ApiToken, uid, with_for_update=True)
            if token is None or token.status != TokenStatus.ACTIVE:
                continue
            original = token.portal_policy
            try:
                actual = await _read(admin, token)
                if actual.temp_until and actual.temp_until <= cutoff:
                    base = actual.values.daily
                    if not base:
                        raise HTTPException(409, "未找到原始日预算")
                    token.portal_policy = {
                        key: value
                        for key, value in actual._policy.items()
                        if key not in {"amount", "until", "base", "ceiling", "pending"}
                    }
                    await remote_call(
                        admin,
                        "POST",
                        "/key/update",
                        json={
                            "key": token.litellm_key_hash,
                            "max_budget": base,
                            "metadata": key_metadata(token),
                        },
                    )
                    actual = await _read(admin, token)
                    if actual.temp_until or actual.ceiling != base:
                        raise HTTPException(409, "未确认额度已恢复")
                token.portal_policy = actual._policy
            except HTTPException:
                token.portal_policy = original | {"pending": True}
                failed += 1
                await audit.append(session, actor, "key_policy.retry", "api_token", str(uid))
                continue
            if original != token.portal_policy:
                await audit.append(
                    session,
                    actor,
                    "key_policy.reconcile",
                    "api_token",
                    str(uid),
                    before=original,
                    after=token.portal_policy,
                )
    return failed
