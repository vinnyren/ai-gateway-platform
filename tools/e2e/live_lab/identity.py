"""Keep real experimentation separate from all seeded departments and customers."""

from typing import Any

import httpx

from portal_api.probes.receipts import PLANS

from . import ADMIN


async def seed_identity(app: Any, idp: Any, base_url: str) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=base_url,
        headers=idp.headers("staff", "admin"),
    ) as client:

        async def create(path: str, **data: Any) -> str:
            r = await client.post("/api/v1/departments" + path, json=data)
            r.raise_for_status()
            return str(r.json()["id"])

        dept = await create("", name="个人套餐内测")
        prefix = "/" + dept
        access = await client.put(
            "/api/v1/departments" + prefix + "/experiment-access",
            json=dict(enabled=True, note="仅本机管理员使用个人编程套餐"),
        )
        access.raise_for_status()
        project = await create(prefix + "/projects", name="内部 Playground")
        employee = await create(prefix + "/employees", idp_subject=ADMIN, display_name="本机管理员")
        token = await create(
            prefix + "/tokens",
            employee_id=employee,
            project_id=project,
            alias="内部 Playground · 计量",
            environment="test",
            models=["exp/" + key for key in PLANS],
            allowed_cidrs=["127.0.0.1/32"],
        )
        app.state.live_identity = dict(
            principal_id=dept, project_id=project, employee_id=employee, token_id=token
        )
    await app.state.restore_live()
