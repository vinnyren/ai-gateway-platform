"""仅向已复核或部署配置的采集服务提交题面。每个任务一次，超时保留待办供授权补录。"""

import asyncio
import ssl
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.plans import BILLING_TZ
from portal_api import audit, service_endpoints, supply_guard
from portal_api.probes import editor, service
from portal_api.probes.banks import ProbeTrace
from portal_api.settings import Settings


async def sample(
    url: str,
    payload: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    ca: str = "",
    pin: bool = False,
) -> ProbeTrace:
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or target.username is not None
        or not target.hostname
        or target.fragment
    ):
        raise ValueError("采集服务地址无效")
    uri, headers, extensions = await service_endpoints.request_url(url, pin=pin)
    async with (
        asyncio.timeout(24),
        httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=22,
            verify=ssl.create_default_context(cafile=ca) if ca else True,
        ) as client,
        client.stream(
            "POST", uri, json=payload, headers=headers, extensions=extensions
        ) as response,
    ):
        response.raise_for_status()
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if len(data) > 1024 * 1024:
                raise ValueError("采集响应过大")
        return ProbeTrace.model_validate_json(data)


async def dispatch(
    factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    key: UUID,
    job: int,
    actor: audit.Actor,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    async with factory() as session:
        c = await service.target(session, key)
        approved = await service_endpoints.bound(session, c.id, "probe")
        url = approved or (
            settings.probe_collectors.get(c.name) if settings.env == "prod" else None
        )
        if not url:
            return False
        at = datetime.now(BILLING_TZ)
        state = await service.board(session, c, at)
        if job not in state.awaiting:
            return False
        task = next(e for e in state.history if e.id == job)
        dataset, items = await editor.snapshot(session, key, at.strftime("%Y-%m"))
        payload: dict[str, Any] = {
            "request_id": job,
            "channel_id": str(key),
            "model": task.model,
            "version": task.version,
            "dataset": dataset,
            "scope": task.scope,
            "temperature": 0,
            "seed": 7,
            "tag": "probe",
            "items": [
                {"key": q.key, "prompt": q.prompt}
                for q in items
                if task.scope == "full" or q.bank in ("F", "R")
            ],
        }
    try:
        trace = await sample(
            url, payload, transport, ca=settings.adapter_ca_file, pin=bool(approved)
        )
        if (
            trace.channel_id != key
            or trace.model != task.model
            or trace.version != task.version
            or trace.dataset != dataset
            or {s.key for s in trace.samples} != {q["key"] for q in payload["items"]}
        ):
            raise ValueError("采集回执与任务范围不符")
        async with factory.begin() as session:
            c = await service.target(session, key, lock=True)
            at = datetime.now(BILLING_TZ)
            state = await service.board(session, c, at)
            result = await service.run(
                session,
                actor,
                c,
                state,
                service.ProbeRunIn(
                    revision=state.revision, note="受控采集回执", request_id=job, evidence=trace
                ),
                at,
            )
            latest = await service.board(session, c, at)
            if result in latest.pending:
                await supply_guard.verification(session, key, result, False)
        return True
    except (httpx.HTTPError, OSError, ValueError, HTTPException):
        async with factory.begin() as session:
            await supply_guard.order(
                session,
                key,
                "验真采集异常",
                "P2",
                "采集超时或证据校验未通过，请核对授权服务并补录任务 " + str(job),
                f"collector:{job}",
            )
        raise HTTPException(502, "采集失败，已保留任务并生成工单。请刷新后补录授权证据。") from None
