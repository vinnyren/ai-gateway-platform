"""An internal audience for the platform catalog and router.

Connection ownership, model bindings and release state are database records.
All mutable fields come from the normal registry, release and price book.
"""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_domain.catalog import ComplianceLevel, Provider
from gw_domain.price_book import PriceBook
from portal_api import audit, catalog_release, price_book, supplier
from portal_api.api.deps import require
from portal_api.api.schemas import ChannelPatch, ModelListingIn
from portal_api.auth import STAFF_REALM, Principal
from portal_api.authz import allowed, roles_in
from portal_api.models import AuditLog, Channel, ChannelStatus, ModelListing
from portal_api.release_models import ProviderConnection
from portal_api.routing_policy import RouteGroup, RoutingPolicy, deployments
from portal_api.routing_simulation import route_candidates

Record = dict[str, Any]
PUBLISH = "routing.internal.publish"


async def scope_for(request: Request, session: AsyncSession) -> "InternalModels | None":
    lock = getattr(request.app.state, "personal_lock", None)
    if lock is None:
        return None
    connections = list(
        await session.scalars(
            select(ProviderConnection)
            .where(ProviderConnection.personal_owner.is_not(None))
            .order_by(ProviderConnection.name)
        )
    )
    bindings = list(
        await session.scalars(select(Channel).where(Channel.personal_connection_id.is_not(None)))
    )
    return InternalModels(
        connections,
        bindings,
        lock,
        request.app.state.settings.personal_origin,
    )


async def visible(request: Request, session: AsyncSession, principal: Principal) -> bool:
    if getattr(request.app.state, "personal_lock", None) is None:
        return False
    return principal.realm == STAFF_REALM and allowed(
        request.app.state.enforcer,
        await roles_in(session, principal, None),
        "personal_plan",
        "read",
    )


async def authorize_write(request: Request, session: AsyncSession, principal: Principal) -> None:
    scope = await scope_for(request, session)
    if (
        scope is None
        or request.client is None
        or request.client.host != "127.0.0.1"
        or request.headers.get("origin") != scope.origin
        or request.headers.get("host") != scope.host
    ):
        raise HTTPException(403, "仅限本机管理后台")
    if not await visible(request, session, principal):
        raise HTTPException(403, "无内部模型权限")
    await require(request, session, principal, None, "personal_plan", "manage")


def revision(data: Record) -> int:
    # Safe integer for the browser. Include every dependency, including the effective price book.
    return int(hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12], 16) or 1


def policy_for(routes: Record) -> RoutingPolicy:
    return RoutingPolicy(
        retries=0,
        groups=[
            RouteGroup(
                name="plan-" + key.removeprefix("exp/"),
                strategy="priority",
                members=["exp/" + item["alias"]],
            )
            for key, item in routes.items()
        ],
    )


class InternalModels:
    def __init__(
        self,
        connections: list[ProviderConnection],
        bindings: list[Channel],
        lock: asyncio.Lock,
        origin: str,
    ):
        self.origin = origin
        self.host = origin.removeprefix("http://")
        self.connections = {c.id: c for c in connections}
        self.bindings = {c.model[4:]: c for c in bindings}
        self.models = {c.model for c in bindings}
        self.names = {c.name for c in bindings}
        self.lock = lock

    def connection(self, alias: str) -> ProviderConnection:
        c = self.bindings.get(alias)
        if (
            not c
            or not c.personal_connection_id
            or c.personal_connection_id not in self.connections
        ):
            raise HTTPException(409, "渠道未关联个人连接")
        return self.connections[c.personal_connection_id]

    def check_owner(self, alias: str, subject: str) -> None:
        if self.connection(alias).personal_owner != subject:
            raise HTTPException(403, "仅限套餐持有人操作")

    async def routes(self, session: AsyncSession) -> tuple[int, Record]:
        log = await session.scalar(
            select(AuditLog).where(AuditLog.action == PUBLISH).order_by(AuditLog.id.desc()).limit(1)
        )
        if not log or not log.after:
            return 0, {}
        policy = RoutingPolicy.model_validate(log.after["policy"])
        disabled = log.after["disabled"]
        if not isinstance(disabled, list):
            raise HTTPException(409, "内部路由版本无效")
        return log.id, {
            "exp/" + g.name.removeprefix("plan-"): dict(
                alias=g.members[0].removeprefix("exp/"), enabled=g.name not in disabled
            )
            for g in policy.groups
        }

    async def publish(
        self, session: AsyncSession, actor: audit.Actor, routes: Record, changed: str | None = None
    ) -> None:
        if not routes.keys() <= self.models or any(
            r["alias"] not in self.bindings for r in routes.values()
        ):
            raise HTTPException(422, "仅支持指定的内部路由和目标")
        if len(routes) > 64:
            raise HTTPException(422, "内部路由最多可配置 64 条")
        policy = policy_for(routes)
        if changed and routes[changed]["enabled"]:
            alias = routes[changed]["alias"]
            config = await self.config(session)
            if not config["models"][alias]["available"]:
                raise HTTPException(409, "目标未上架或渠道不可用")
            policy_for({changed: routes[changed]}).check(
                await deployments(session, internal=self.names)
            )
        await audit.append(
            session,
            actor,
            PUBLISH,
            "routing",
            "internal",
            after=dict(
                policy=policy.model_dump(mode="json"),
                disabled=["plan-" + k[4:] for k, v in routes.items() if not v["enabled"]],
            ),
        )

    async def target(self, session: AsyncSession, route: str) -> str:
        _, routes = await self.routes(session)
        if route not in routes or not routes[route]["enabled"]:
            raise HTTPException(409, "路由已停用或未配置")
        policy = policy_for({route: routes[route]})
        candidates = await deployments(session, internal=self.names)
        try:
            policy.check(candidates)
        except ValueError as e:
            raise HTTPException(409, "路由目标未就绪") from e
        names = route_candidates(policy, candidates).get(policy.groups[0].name, [])
        if len(names) != 1 or names[0] not in self.names:
            raise HTTPException(409, "路由需要唯一的已投影目标")
        return next(a for a, c in self.bindings.items() if c.name == names[0])

    async def config(self, session: AsyncSession) -> Record:
        latest = await price_book.latest(session)
        book = PriceBook.parse(latest.content) if latest else None
        route_version, routes = await self.routes(session)
        config: Record = dict(
            channels={},
            models={},
            routes=routes,
            routeVersion=route_version,
            priceVersion=latest.version if latest else 0,
        )
        releases = {
            r.model: r
            for r in (
                await session.execute(
                    text(
                        "SELECT model,revision,live,draft,status FROM catalog_release "
                        "WHERE model=ANY(:models)"
                    ),
                    {"models": list(self.models)},
                )
            ).mappings()
        }
        # Successful version probes are actual receipts. A subsequent mismatch invalidates them.
        checks = {
            r.channel_id: r
            for r in (
                await session.execute(
                    text("""
           SELECT DISTINCT ON(channel_id) channel_id, evidence->>'error' AS error,
             evidence->>'model' AS model, evidence->>'end' AS checked,
             evidence->>'credentialVersion' AS credential
           FROM internal_call_receipt
           WHERE (evidence->>'action'='test' AND evidence->>'error'=''
                  AND evidence->>'verified'='true')
             OR evidence->>'error'='version'
           ORDER BY channel_id,started_at DESC
        """)
                )
            ).mappings()
        }
        for c, listing in await session.execute(
            select(Channel, ModelListing)
            .outerjoin(ModelListing, ModelListing.model == Channel.model)
            .where(Channel.name.in_(self.names))
            .order_by(Channel.name)
        ):
            a = c.model[4:]
            connection = self.connection(a)
            provider, version = connection.name, c.upstream_model
            if (
                c.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT
                or c.model != "exp/" + a
                or c.base_url != connection.base_url
                or connection.compliance_level != ComplianceLevel.INTERNAL_EXPERIMENT
                or c.provider != Provider.OPENAI_COMPATIBLE
                or c.secret_sealed
                or c.max_retries != 0
                or not 1 <= (c.rpm or 0) <= 6
                or not 10 <= (c.timeout_seconds or 0) <= 120
                or c.model_kind.mode != "chat"
            ):
                raise HTTPException(409, "内部渠道的实际端点、版本或使用范围与登记不符")
            check = checks.get(c.id)
            checked = (
                int(check.checked)
                if check
                and check.checked
                and not check.error
                and check.model == version
                and check.credential == str(connection.revision)
                else None
            )
            release = releases.get(c.model)
            spec = (release.live or release.draft) if release else None
            enabled = c.status == ChannelStatus.ACTIVE
            block = await supplier.block_reason(session, c, await supplier.load(session, c.id))
            held = await session.scalar(
                text(
                    "SELECT 1 FROM supply_monitor WHERE channel_id=:id "
                    "AND (state IN ('open','held') OR contract_end<=now())"
                ),
                {"id": c.id},
            )
            ready = bool(
                enabled
                and c.base_url == connection.base_url
                and (not connection.expires_at or connection.expires_at > datetime.now(UTC))
                and c.projected_at
                and not c.projection_error
                and not held
                and not block
            )
            config["channels"][a] = dict(
                id=str(c.id),
                name=c.name,
                connectionId=str(connection.id),
                credentialVersion=connection.revision,
                enabled=enabled,
                ready=ready,
                rpm=c.rpm,
                timeout=c.timeout_seconds,
                endpoint=c.base_url,
                updated=c.updated_at.isoformat(),
            )
            listed = bool(
                listing
                and not listing.hidden
                and release
                and release.status == "live"
                and release.live
                and spec
                and spec["audience"] == "preview"
                and spec["version"] == version
            )
            rule = book.cost_rule(c.name) if book else None
            price = bool(rule and book and book.channels[c.name].model == c.model)
            config["models"][a] = dict(
                kind=c.model_kind.value,
                model=version,
                provider=provider,
                checked=checked,
                listed=listed,
                title=listing.display_name if listing else version,
                limit=spec["max_output"] if spec else 1024,
                release=release.revision if release else 0,
                priced=price,
                available=bool(ready and price and checked and listed),
                inputRate=rule.base.input if rule else 0,
                outputRate=rule.base.output if rule else 0,
            )
        config["revision"] = revision(config)
        return config

    async def guard(self, session: AsyncSession, request: Request) -> Record:
        if self.lock.locked():
            raise HTTPException(409, "请求执行中，稍后再改配置")
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('portal.routing'))"))
        config = await self.config(session)
        expected = request.headers.get("x-config-revision")
        if expected != str(config["revision"]):
            raise HTTPException(409, "配置已改变，请刷新后重新核对")
        return config

    async def update_channel(
        self, session: AsyncSession, c: Channel, body: ChannelPatch, request: Request
    ) -> None:
        await self.guard(session, request)
        if (
            body.model_fields_set - {"rpm", "timeout_seconds", "status", "note"}
            or body.status == "archived"
            or ("rpm" in body.model_fields_set and not 1 <= (body.rpm or 0) <= 6)
            or (
                "timeout_seconds" in body.model_fields_set
                and not 10 <= (body.timeout_seconds or 0) <= 120
            )
        ):
            raise HTTPException(422, "仅允许启停、1–6 RPM 和 10–120 秒超时")

    async def release(
        self,
        session: AsyncSession,
        actor: audit.Actor,
        model: str,
        body: ModelListingIn,
        request: Request,
    ) -> None:
        config = await self.guard(session, request)
        item = config["models"][model[4:]]
        limit = request.headers.get("x-max-output", str(item["limit"]))
        if (
            body.vendor != item["provider"]
            or not limit.isdecimal()
            or len(limit) > 4
            or not 64 <= int(limit) <= 4096
            or body.capabilities != ["chat"]
        ):
            raise HTTPException(422, "仅限对话模型，输出上限 64–4096")
        if not body.hidden and not (
            config["channels"][model[4:]]["ready"] and item["checked"] and item["priced"]
        ):
            raise HTTPException(409, "上架前需渠道就绪、试调通过和有效成本价")
        await self.write_release(session, actor, model, body, int(limit), config["priceVersion"])

    async def write_release(
        self,
        session: AsyncSession,
        actor: audit.Actor,
        model: str,
        body: ModelListingIn,
        limit: int,
        version: int,
    ) -> None:
        spec = catalog_release.ProductSpec(
            listing=body,
            max_output=limit,
            price_version=version,
            audience="preview",
            version=self.bindings[model[4:]].upstream_model,
        )
        await catalog_release.persist_release(
            session,
            dict(
                model=model,
                author=actor.subject,
                legacy=False,
                live=None if body.hidden else spec,
                draft=spec if body.hidden else None,
                status="retired" if body.hidden else "live",
                reviewer=None,
                message="仅限内部本人编程",
                proof=None,
            ),
        )
        await audit.append(
            session,
            actor,
            "catalog.retire" if body.hidden else "catalog.internal.publish",
            "catalog_release",
            model,
            after=spec.model_dump(mode="json"),
        )

    async def products(self, session: AsyncSession) -> list[catalog_release.ProductLine]:
        config = await self.config(session)
        result = []
        for r in (
            await session.execute(
                text("SELECT * FROM catalog_release WHERE model=ANY(:models) ORDER BY model"),
                {"models": list(self.models)},
            )
        ).mappings():
            a = r.model[4:]
            item = config["models"][a]
            result.append(
                catalog_release.ProductLine.model_validate(
                    dict(r)
                    | dict(
                        price_in=item["inputRate"],
                        price_out=item["outputRate"],
                        price_fixed=None,
                        price_hit=None,
                        price_fill=None,
                        feeds=[
                            dict(
                                channel=config["channels"][a]["name"],
                                model=r.model,
                                version=item["model"],
                                kind=item["kind"],
                                mode="chat",
                                limits=None,
                                status="ready" if item["available"] else "blocked",
                                reason="内部使用",
                                evidence=str(item["checked"] or ""),
                            )
                        ],
                    )
                )
            )
        return result
