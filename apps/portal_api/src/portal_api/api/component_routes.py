"""集成核对只查询已配置的服务。响应和审计均不含 URL、凭据与原始配置。"""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gw_contracts import price_snapshot, valkey
from gw_contracts.clickhouse_migrate import migrations
from gw_domain.price_book import PriceBook
from portal_api import audit, channels, price_book
from portal_api.api.deps import ActorDep, PrincipalDep, SessionDep, require
from portal_api.auth import STAFF_REALM
from portal_api.models import Base, Channel, ChannelStatus
from portal_api.release_models import ReleaseBinding
from portal_api.settings import Settings

router = APIRouter(prefix="/api/v1/integrations")


class ComponentCheck(BaseModel):
    component: str
    expected: str
    actual: str
    state: Literal["matched", "different", "unavailable", "unconfigured", "partial"]
    checked_at: datetime
    action: str
    permission: str
    route: str


def _version(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:12]


async def deployment_versions(
    session: AsyncSession,
    local: list[Channel],
    remote: list[dict[str, Any]],
    book: PriceBook | None,
) -> tuple[str, str]:
    """只比较受管字段。密钥与网关生成的属性永远不进入摘要。"""
    deployed = {
        item["model_info"]["id"]: item
        for item in remote
        if (item.get("model_info") or {}).get("id")
    }
    bindings = {item.channel_id: item for item in await session.scalars(select(ReleaseBinding))}
    expected = {}
    actual: dict[str, object] = {}
    for channel in local:
        if channel.status != ChannelStatus.ACTIVE:
            if channel.name in deployed:
                actual[channel.name] = "inactive-present"
            continue
        config = channels.desired_deployment(
            channel, None, book.cost_rule(channel.name) if book else None
        )
        if binding := bindings.get(channel.id):
            await channels.release_deployment(session, channel, binding, config)
        fields = {k: v for k, v in config.litellm_params.items() if k != "api_key"}
        expected[channel.name] = [config.model_name, fields, config.model_info]
        observed = deployed.get(channel.name)
        if observed:
            params = observed.get("litellm_params") or {}
            info = observed.get("model_info") or {}
            actual[channel.name] = [
                observed.get("model_name"),
                {k: params.get(k) for k in fields},
                {
                    k: info.get(k)
                    for k in set(config.model_info)
                    | {key for key in info if key.startswith("gw_") and info[key] is not None}
                },
            ]
    return _version(expected), _version(actual)


@router.get("/checks")
async def checks(
    request: Request,
    response: Response,
    session: SessionDep,
    principal: PrincipalDep,
    actor: ActorDep,
) -> list[ComponentCheck]:
    if principal.realm != STAFF_REALM:
        raise HTTPException(403, "仅限员工")
    for perm in ("integration", "maintenance"):
        await require(request, session, principal, None, perm, "read")
    state = request.app.state
    config: Settings = state.settings
    local = list(await session.scalars(select(Channel)))
    published = await price_book.latest(session)
    book = PriceBook.parse(published.content) if published else None
    version = published.version if published else None
    expected_schema = {(t.name, c.name) for t in Base.metadata.tables.values() for c in t.columns}
    actual_schema = set(
        (
            await session.execute(
                text(
                    "SELECT table_name,column_name FROM information_schema.columns "
                    "WHERE table_schema=current_schema()"
                )
            )
        ).all()
    )
    pg_version = await session.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))

    async def pg() -> tuple[str, str]:
        return str(len(expected_schema)), str(len(actual_schema & expected_schema))

    async def ch() -> tuple[str, str]:
        expected = {n for n, _ in migrations()}
        applied = {
            r["version"]
            for r in await state.clickhouse.query("SELECT version FROM schema_migrations")
        }
        return _version(sorted(expected)), _version(sorted(expected & applied))

    async def cache() -> tuple[str, str]:
        client = valkey.connect(config.valkey_url)
        try:
            got = await price_snapshot.load_current(client)
            expected = f"v{version} · " + _version(book.sell_snapshot()) if book else "未发布"
            actual = f"v{got.version} · " + _version(got.sell) if got else "未发布"
            return expected, actual
        finally:
            await client.aclose()

    async def deployments() -> tuple[str, str]:
        return await deployment_versions(
            session, local, await state.litellm.list_deployments(), book
        )

    async def issuers() -> tuple[str, str]:
        return str(1 + bool(config.oidc_customer_issuer)), str(
            await state.token_verifier.check_issuers()
        )

    async def objects() -> tuple[str, str]:
        store = state.vouchers
        await asyncio.to_thread(store.client.head_bucket, Bucket=store.bucket)
        return "凭证桶", "已访问"

    async def langfuse() -> tuple[str, str]:
        async with httpx.AsyncClient(follow_redirects=False, timeout=2, trust_env=False) as client:
            r = await client.get(config.langfuse_health_url)
            r.raise_for_status()
        return "健康端点", "可连接"

    async def notify() -> tuple[str, str]:
        return (
            "短信和邮件",
            "短信"
            + ("已加载" if state.sms and state.sms.gateway else "未加载")
            + " · 邮件"
            + ("已配置" if config.smtp_host and config.smtp_from else "未配置"),
        )

    async def probe(
        name: str,
        target: str,
        run: Callable[[], Awaitable[tuple[str, str]]] | None,
        action: str,
        permission: str,
        route: str,
        *,
        partial: bool = False,
    ) -> ComponentCheck:
        result = ComponentCheck(
            component=name,
            expected=target,
            actual="—",
            checked_at=datetime.now(UTC),
            state="unconfigured",
            action=action,
            permission=permission,
            route=route,
        )
        if run:
            try:
                async with asyncio.timeout(3):
                    desired, observed = await run()
                result.expected = f"{target} · {desired}"
                result.actual = observed
                result.state = (
                    "partial" if partial else "matched" if desired == observed else "different"
                )
            except Exception:
                result.state = "unavailable"
        return result

    rows = list(
        await asyncio.gather(
            probe(
                "PostgreSQL",
                f"迁移 {pg_version} 所需列",
                pg,
                "核对迁移记录",
                "maintenance:read",
                "/admin/runtime",
            ),
            probe(
                "ClickHouse",
                "迁移集",
                ch if state.clickhouse else None,
                "检查各副本迁移",
                "maintenance:read",
                "/admin/runtime",
            ),
            probe(
                "Valkey",
                "售价快照",
                cache,
                "核查价目发布与同步",
                "price_book:read",
                "/admin/price-books",
            ),
            probe(
                "LiteLLM",
                "部署指纹",
                deployments,
                "逐渠道比较与回退",
                "channel:read",
                "/admin/channels",
            ),
            probe(
                "Keycloak",
                "签名键可用的身份源数",
                issuers,
                "核查身份源与授权",
                "staff_role:read",
                "/admin/system/roles",
            ),
            probe(
                "对象存储",
                "对象访问",
                objects if state.vouchers and hasattr(state.vouchers, "client") else None,
                "核对留存与恢复证据",
                "governance:read",
                "/admin/governance",
                partial=True,
            ),
            probe(
                "消息渠道",
                "运行配置",
                notify,
                "核对通知记录与重试",
                "sms:read",
                "/admin/sms",
                partial=True,
            ),
            probe(
                "Langfuse",
                "连通性",
                langfuse if config.langfuse_health_url else None,
                "检查自托管健康端点和采集端",
                "observability:read",
                "/admin/insights",
                partial=True,
            ),
        )
    )
    await audit.append(
        session,
        actor,
        "integration.verify",
        "platform_setting",
        "checks",
        after={row.component: row.state for row in rows},
    )
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return rows
