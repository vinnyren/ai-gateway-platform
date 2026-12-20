"""Resolve approved destinations at execution time, including scheduled work."""

import asyncio
from typing import Literal
from uuid import UUID

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from portal_api import personal_endpoint
from portal_api.settings import Settings

Kind = Literal["trial", "supplier", "probe", "mcp", "guard", "pass", "agent", "subscription"]
BOUND = {"trial", "supplier", "probe"}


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
