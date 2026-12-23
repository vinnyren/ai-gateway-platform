"""仅在独立测试台模拟三条渠道。没有凭证，所有探针使用内存传输。"""

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from fastapi import FastAPI

from gw_domain.plans import BILLING_TZ
from portal_api import probe_schedule
from portal_api.models import Channel
from portal_api.probes import service
from portal_api.probes.banks import Scope
from portal_api.probes.gateway import Scenario, collect, simulator


async def seed_probes(
    app: FastAPI, headers: Callable[[str, str], dict[str, str]], *, demo: bool = True
) -> dict[str, Any]:
    tag = uuid.uuid4().hex[:8]
    name, model = f"probe-{tag}", f"chat-{tag}"
    at = datetime.now(BILLING_TZ)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://e2e/api/v1",
        headers=headers("staff", "admin"),
    ) as client:

        async def create(alias: str, provider: str, version: str = "demo-v1") -> uuid.UUID:
            response = await client.post(
                "/channels",
                json={
                    "name": alias,
                    "model": model,
                    "compliance_level": "official",
                    "provider": provider,
                    "upstream_model": version,
                },
            )
            response.raise_for_status()
            return uuid.UUID(response.json()["id"])

        target = await create(name, "openai")
        direct = await create("direct-" + tag, "deepseek")
        control = await create("control-" + tag, "deepseek", "demo-small")
        if demo:
            path = f"/integrations/probes/{target}"
            created = await client.post(
                path + "/profiles", json={"revision": 0, "note": "本地五库演练"}
            )
            created.raise_for_status()
            run = await client.post(
                path + "/runs",
                json={
                    "revision": created.json(),
                    "note": "上游版本偏差演练",
                    "scenario": "mismatch",
                },
            )
            run.raise_for_status()
    reference = service.ProbeReference(
        baseline=collect(simulator("normal"), direct, model, "demo-v1", at, "full"),
        positive=collect(simulator("normal"), direct, model, "demo-v1", at, "full"),
        negative=collect(simulator("degraded"), control, model, "demo-small", at, "full"),
    )
    return {
        "target": target,
        "direct": direct,
        "control": control,
        "name": name,
        "model": model,
        "reference": reference,
    }


def mount_probe_fixtures(app: FastAPI, headers: Callable[[str, str], dict[str, str]]) -> None:
    @app.post("/e2e/staff/probes", include_in_schema=False)
    async def probes(demo: bool = False) -> dict[str, Any]:
        return await seed_probes(app, headers, demo=demo)

    @app.post("/e2e/staff/probes/{channel_id}", include_in_schema=False)
    async def sample(
        channel_id: uuid.UUID, scenario: Scenario = "normal", scheduled: bool = False
    ) -> dict[str, Any]:
        if scheduled:
            await probe_schedule.schedule(app.state.sessionmaker, datetime.now(BILLING_TZ))
        async with app.state.sessionmaker() as session:
            channel = await session.get(Channel, channel_id)
            now = datetime.now(BILLING_TZ)
            state = await service.board(session, channel, now)
            scope: Scope = (
                next((e.scope for e in state.history if e.id in state.awaiting), "full")
                if scheduled
                else "full"
            )
            return collect(
                simulator(scenario), channel_id, channel.model, channel.upstream_model, now, scope
            ).model_dump(mode="json")
