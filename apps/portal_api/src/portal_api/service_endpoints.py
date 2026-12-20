"""Resolve approved destinations at execution time, including scheduled work."""

import asyncio
import posixpath
from typing import Literal
from urllib.parse import unquote, urlsplit
from uuid import UUID

import httpx
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import personal_endpoint
from portal_api.settings import Settings

Kind = Literal["trial", "supplier", "probe", "mcp", "guard", "pass", "agent", "subscription"]
BOUND = {"trial", "supplier", "probe"}


def _scope_key(base: str) -> str:
    parts = urlsplit(base)
    host = (parts.hostname or "").lower().rstrip(".")
    path = posixpath.normpath("/" + unquote(parts.path).lower().strip("/")).rstrip("/")
    return host + path


def personal_path(base: str) -> bool:
    value = _scope_key(base)
    return value.startswith("coding.") or any(
        part in {"coding", "tokenplan", "personal"} for part in value.split("/")[1:]
    )


async def require_scope(db: AsyncSession, base: str, *, personal: bool) -> None:
    # Serialize assignments across channel, provider and service registries.
    key = _scope_key(base)
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:host,73094182))"),
        {"host": key.split("/")[0]},
    )
    if not personal and personal_path(base):
        raise HTTPException(422, "个人编程套餐请通过内部个人渠道接入")
    existing = await db.scalars(
        text("""
       SELECT base_url FROM provider_connection
       WHERE (personal_owner IS NOT NULL)<>:personal
       UNION SELECT base_url FROM channel WHERE base_url IS NOT NULL
           AND (personal_connection_id IS NOT NULL)<>:personal
       UNION SELECT url FROM service_endpoint WHERE :personal AND state='active'
    """),
        {"personal": personal},
    )
    if any(
        (key + "/").startswith(other + "/") or (other + "/").startswith(key + "/")
        for other in (_scope_key(str(candidate)) for candidate in existing)
    ):
        raise HTTPException(409, "个人套餐地址与其他业务地址必须独立")


async def bound(db: AsyncSession, channel: UUID, kind: Kind) -> str | None:
    result = await db.scalar(
        text("""
        SELECT url FROM service_endpoint
        WHERE channel_id=:id AND kind=:kind AND state='active'
        """),
        {"id": channel, "kind": kind},
    )
    return str(result) if result else None


async def configured(db: AsyncSession, settings: Settings) -> Settings:
    """Augment infrastructure defaults without modifying process-wide settings."""
    targets = dict(settings.gateway_targets)
    plans = list(settings.subscription_bases)
    rows = await db.execute(
        text("""
        SELECT kind,name,url FROM service_endpoint
        WHERE state='active' AND channel_id IS NULL ORDER BY name
    """)
    )
    for row in rows:
        if row.kind == "subscription":
            plans.append(row.url)
        else:
            targets[f"{row.kind}.{row.name}"] = row.url
    return settings.model_copy(update={"gateway_targets": targets, "subscription_bases": plans})


async def request_url(
    url: str, *, pin: bool, suffix: str = ""
) -> tuple[str | httpx.URL, dict[str, str], dict[str, str]]:
    if not pin:
        return url + suffix, {}, {}
    endpoint, host = await asyncio.to_thread(personal_endpoint.destination, url, suffix)
    return endpoint, {"Host": host}, {"sni_hostname": host}
