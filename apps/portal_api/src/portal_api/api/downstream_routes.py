"""下游客户管理。只向有全局权限的员工开放，所有变更先记意图再记执行结果。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError, WatchError
from sqlalchemy import Select, select

from gw_contracts import valkey
from gw_contracts.downstream import (
    ACCESS_KEY,
    DELIVERIES,
    READY_KEY,
    CustomerAccess,
    CustomerDelivery,
    CustomerIdentifier,
)
from portal_api import audit
from portal_api.api.deps import ActorDep, LiteLLMDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.downstream import (
    CustomerAdmin,
    CustomerChange,
    CustomerDay,
    CustomerDirectory,
    CustomerNode,
    Entity,
    IncreaseChange,
    IncreaseQueue,
    Note,
    TemplateChange,
)
from portal_api.gateway_resources import remote_call
from portal_api.models import ApiToken, TokenStatus


def _admin(litellm: LiteLLMDep) -> CustomerAdmin:
    return CustomerAdmin(litellm)


Admin = Annotated[CustomerAdmin, Depends(_admin)]


async def _read(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工访问")
    await require(request, session, principal, None, "integration", "read")


async def _write(request: Request, session: SessionDep, principal: PrincipalDep) -> None:
    await require(request, session, principal, None, "integration", "manage")


router = APIRouter(prefix="/api/v1/downstream", dependencies=[Depends(_read)])
MANAGE = [Depends(_write)]


@asynccontextmanager
async def _record(
    session: SessionDep,
    actor: ActorDep,
    operation: str,
    target: str,
    body: CustomerChange | TemplateChange | IncreaseChange | CustomerPolicy,
) -> AsyncIterator[None]:
    details = body.model_dump(mode="json", exclude={"note"}, exclude_unset=True)

    async def entry(status: str) -> None:
        await audit.append(
            session,
            actor,
            f"downstream.{operation}.{status}",
            "downstream",
            target[:100],
            after=details,
            note=body.note,
        )
        await session.commit()

    await entry("requested")
    try:
        yield
    except Exception:
        await session.rollback()
        await entry("unconfirmed")
        raise
    await entry("applied")


@router.get("")
async def directory(admin: Admin) -> CustomerDirectory:
    return await admin.directory()


@router.get("/legacy")
async def legacy(
    admin: Admin, page: int = Query(1, ge=1), search: str = Query("", max_length=256)
) -> list[CustomerNode]:
    return await admin.legacy(page, search)


@router.get("/usage")
async def usage(
    admin: Admin,
    kind: Entity,
    entity_id: CustomerIdentifier,
    start: date,
    end: date,
    model: str = Query("", max_length=256),
) -> list[CustomerDay]:
    return await admin.usage(kind, entity_id, start, end, model)


@router.get("/increases")
async def increases(admin: Admin, page: int = Query(1, ge=1)) -> IncreaseQueue:
    return await admin.queue(page)


@router.post("/increases", status_code=204, dependencies=MANAGE)
async def increase(
    admin: Admin, session: SessionDep, actor: ActorDep, body: IncreaseChange
) -> None:
    async with _record(session, actor, "increase." + body.action, body.id, body):
        await admin.increase(body)


@router.post("/entities", status_code=204, dependencies=MANAGE)
async def change(admin: Admin, session: SessionDep, actor: ActorDep, body: CustomerChange) -> None:
    async with _record(session, actor, f"{body.kind}.{body.action}", body.id, body):
        await admin.change(body)


@router.put("/templates", status_code=204, dependencies=MANAGE)
async def templates(
    admin: Admin, session: SessionDep, actor: ActorDep, body: TemplateChange
) -> None:
    async with _record(session, actor, "templates", body.org_id or "global", body):
        await admin.templates(body)


class CustomerPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token_id: UUID | None
    org_alias: CustomerIdentifier | None
    strict: bool
    webhook: bool
    revision: int
    note: Note


class CustomerToken(BaseModel):
    id: UUID
    alias: str


class CustomerConnection(BaseModel):
    token_id: UUID | None
    org_alias: CustomerIdentifier | None
    strict: bool
    webhook: bool
    revision: int
    signer_online: bool
    deliveries: list[CustomerDelivery]
    tokens: list[CustomerToken]


def _client(request: Request) -> Redis:
    settings = request.app.state.settings
    return valkey.connect(getattr(settings, "gateway_valkey_url", "") or settings.valkey_url)


def _eligible(request: Request) -> Select[ApiToken]:
    query = select(ApiToken).where(
        ApiToken.status == TokenStatus.ACTIVE,
        ApiToken.litellm_key_hash.is_not(None),
        ApiToken.expires_at.is_(None) | (ApiToken.expires_at > datetime.now(UTC)),
    )
    if not request.app.state.settings.internal_control_enabled:
        query = query.where(ApiToken.department_id.is_(None))
    return query


@router.get("/connection", dependencies=MANAGE)
async def connection(request: Request, session: SessionDep) -> CustomerConnection:
    try:
        async with _client(request) as client:
            raw, online = await client.mget(ACCESS_KEY, READY_KEY)
            access = CustomerAccess.model_validate_json(raw) if raw else CustomerAccess()
            deliveries = await client.lrange(DELIVERIES, 0, 99)
    except (RedisError, ValueError):
        raise HTTPException(503, "无法读取网关接入设置") from None
    tokens = await session.scalars(_eligible(request).order_by(ApiToken.created_at.desc()))
    return CustomerConnection(
        token_id=access.token_id,
        org_alias=access.org_alias,
        strict=access.strict,
        webhook=access.webhook,
        revision=access.revision,
        signer_online=bool(online),
        deliveries=[CustomerDelivery.model_validate_json(row) for row in deliveries],
        tokens=[CustomerToken(id=t.id, alias=t.alias) for t in tokens],
    )


@router.put("/connection", status_code=204, dependencies=MANAGE)
async def configure(
    request: Request, session: SessionDep, actor: ActorDep, body: CustomerPolicy
) -> None:
    async with _record(session, actor, "connection", "application", body):
        digest = ""
        if body.token_id:
            token = await session.scalar(_eligible(request).where(ApiToken.id == body.token_id))
            if not token or not token.litellm_key_hash:
                raise HTTPException(422, "令牌无效或已失效")
            digest = token.litellm_key_hash
        elif body.org_alias:
            raise HTTPException(422, "限制组织前请先选择令牌")
        try:
            async with _client(request) as client, client.pipeline() as pipe:
                await pipe.watch(ACCESS_KEY)
                raw = await pipe.get(ACCESS_KEY)
                current = CustomerAccess.model_validate_json(raw) if raw else CustomerAccess()
                if current.revision != body.revision:
                    raise HTTPException(409, "设置已更改，请刷新后核对")
                if body.webhook and not current.webhook and not await pipe.get(READY_KEY):
                    raise HTTPException(422, "没有已配置签名回调的在线网关")
                updated = CustomerAccess(
                    token_id=body.token_id,
                    key_hash=digest,
                    org_alias=body.org_alias,
                    strict=body.strict,
                    webhook=body.webhook,
                    revision=body.revision + 1,
                )
                pipe.multi()  # type: ignore[no-untyped-call]
                pipe.set(ACCESS_KEY, updated.model_dump_json())
                await pipe.execute()
        except WatchError:
            raise HTTPException(409, "设置已更改，请刷新后核对") from None
        except (RedisError, ValueError):
            raise HTTPException(503, "网关接入设置写入结果未知，请先刷新核对") from None


class CallLookup(BaseModel):
    kind: Entity
    entity_id: CustomerIdentifier
    call_id: str = Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9_:.@/+\-]+$")


class CustomerCharge(BaseModel):
    model: str
    tokens: int
    spend: float
    duration_ms: float | None
    status: str


async def charges(litellm: LiteLLMDep, body: CallLookup) -> list[CustomerCharge]:
    """请求标识可能由客户端指定，须再比对客户归属。响应按白名单构造。"""
    data = await remote_call(litellm, "GET", "/spend/logs", params={"request_id": body.call_id})
    if not isinstance(data, list):
        raise HTTPException(502, "无法识别网关用量日志")
    results = []
    for row in data:
        if not isinstance(row, dict) or body.call_id not in (
            row.get("request_id"),
            row.get("litellm_call_id"),
        ):
            continue
        metadata = row.get("metadata") or {}
        if not isinstance(metadata, dict):
            continue
        if body.kind == "legacy":
            if (
                metadata.get("user_api_key_customer_org_id")
                or row.get("end_user") != body.entity_id
            ):
                continue
        else:
            name = "org" if body.kind == "organization" else body.kind
            if metadata.get(f"user_api_key_customer_{name}_id") != body.entity_id:
                continue
        status = row.get("status")
        results.append(
            CustomerCharge(
                model=str(row.get("model_group") or row.get("model") or "—")[:128],
                tokens=row.get("total_tokens") or 0,
                spend=row.get("spend") or 0,
                duration_ms=row.get("request_duration_ms"),
                status=status if status in ("success", "failure", "failed", "error") else "unknown",
            )
        )
    return results


@router.post("/charges")
async def lookup(
    body: CallLookup,
    request: Request,
    response: Response,
    litellm: LiteLLMDep,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> list[CustomerCharge]:
    await require(request, session, principal, None, "observability", "read")
    response.headers["Cache-Control"] = "no-store"
    results = await charges(litellm, body)
    await audit.append(
        session,
        actor,
        "downstream.lookup",
        "downstream",
        body.entity_id,
        after={"kind": body.kind, "matches": len(results)},
    )
    await session.commit()
    return results
