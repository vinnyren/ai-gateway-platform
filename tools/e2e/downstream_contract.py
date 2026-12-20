"""仅在独立临时的本地代理与空测试库运行。创建模拟令牌，检查登记、计费和硬预算。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from gw_contracts import valkey
from gw_contracts.downstream import ACCESS_KEY, CustomerAccess
from gw_contracts.litellm_admin import LiteLLMAdmin
from portal_api.downstream import (
    CustomerAdmin,
    CustomerChange,
    CustomerTemplate,
    Entity,
    IncreaseChange,
    TemplateChange,
)


async def verify() -> None:
    url = os.environ["LITELLM_CONTRACT_URL"]
    model_name = os.environ.get("LITELLM_CONTRACT_MODEL", "mock-chat")
    if model_name.startswith(("exp/", "probe/")):
        raise SystemExit("合约测试禁止使用个人套餐")
    store = os.environ["LITELLM_CUSTOMER_CONTRACT_VALKEY_URL"]
    if not all(
        urlsplit(endpoint).hostname in {"127.0.0.1", "localhost", "::1"}
        for endpoint in (url, store)
    ):
        raise SystemExit("只在本机临时测试库运行")
    tx = uuid4()
    admin = LiteLLMAdmin.create(url, os.environ["LITELLM_CONTRACT_KEY"])
    client = CustomerAdmin(admin)
    org, member = "org-" + tx.hex, "m-" + tx.hex

    async def change(kind: Entity, target: str, action: Any, **kwargs: Any) -> None:
        await client.change(
            CustomerChange(kind=kind, id=target, action=action, note="契约验证", **kwargs)
        )

    async with valkey.connect(store) as cache, httpx.AsyncClient(base_url=url) as api:
        if (await client.directory()).organizations or await cache.exists(ACCESS_KEY):
            raise SystemExit("客户目录或接入设置非空，停止验证")
        await admin.ensure_team(str(tx), "contract-test")
        issued = await admin.generate_key(
            str(tx),
            str(tx),
            models=[model_name],
            metadata={
                "token_id": str(tx),
                "kind": "internal",
                "department_id": str(tx),
                "employee_id": str(tx),
            },
        )

        async def infer(alias: str) -> int:
            response = await api.post(
                "/v1/chat/completions",
                json={"model": model_name, "messages": [{"role": "user", "content": "ping"}]},
                headers={
                    "Authorization": "Bearer " + issued.plaintext,
                    "x-litellm-customer-org-alias": alias,
                    "x-litellm-customer-member-id": member,
                },
            )
            return response.status_code

        raw = CustomerAccess(token_id=tx, key_hash=issued.key_hash, org_alias=org).model_dump_json()
        try:
            assert await infer("untrusted") == 403
            if not await cache.set(ACCESS_KEY, raw, nx=True, ex=180):
                raise SystemExit("接入设置发生变化")
            assert await infer("outside") == 403
            assert not (await client.directory()).organizations
            assert await infer(org) == 200
            directory = await client.directory()
            assert directory.members[0].id == member and directory.teams[0].id == org + ":default"
            scopes: list[tuple[Entity, str]] = [
                ("organization", org),
                ("team", org + ":default"),
                ("member", member),
            ]
            async with asyncio.timeout(60):
                for kind, target in scopes:
                    while True:
                        day = datetime.now(UTC).date()
                        usage = await client.usage(kind, target, day - timedelta(days=1), day, "")
                        if any(
                            row.metrics.successful_requests and row.metrics.total_tokens > 0
                            for row in usage
                        ):
                            break
                        await asyncio.sleep(2)
            await change("member", member, "update", budget={"max_budget": 0})
            assert await infer(org) == 429
            print("入口权限、自动登记、三层用量与硬预算通过")
            templates = directory.organizations[0].templates
            assert templates
            await client.templates(
                TemplateChange(
                    org_id=org,
                    expected_revision=templates.budget_groups_revision,
                    default_budget_template="sample",
                    default_budgets=[
                        CustomerTemplate(
                            name="sample", max_budget=50, cap_policy="pause_allow_increase"
                        )
                    ],
                    note="模板",
                )
            )
            await change(
                "team",
                "sales",
                "create",
                parent_org_id=org,
                alias="销售",
                budget={"max_budget": 200},
            )
            await change("member", "agent", "create", parent_org_id=org, parent_team_ids=["sales"])
            for approve in (False, True):
                await client.increase(
                    IncreaseChange(
                        id="agent",
                        action="request",
                        requested_max_budget=100,
                        expires_at=datetime.now(UTC) + timedelta(hours=1),
                        note="临时预算",
                    )
                )
                pending = next(
                    r
                    for r in (await client.queue(1)).requests
                    if r.customer_member_id == "agent" and r.status == "pending_review"
                )
                await client.increase(
                    IncreaseChange(
                        id=pending.request_id,
                        action="approve" if approve else "reject",
                        note="处理",
                    )
                )
            await change("legacy", member, "create", alias="旧记录", budget={"max_budget": 20})
            await change("legacy", member, "update", alias="已停用", blocked=True)
            assert (await client.legacy(1, member))[0].blocked
            await change("legacy", member, "delete")
            await change("member", "agent", "delete")
            await change("team", "sales", "delete")
            for kind, target in reversed(scopes):
                await change(kind, target, "delete")
            print("模板、提额审核、旧版用户和三级删除通过")
        finally:
            await cache.eval(
                "if redis.call('get',KEYS[1]) == ARGV[1] then "
                "return redis.call('del',KEYS[1]) end return 0",
                1,
                ACCESS_KEY,
                raw,
            )
            await admin.delete_keys([issued.key_hash])
            await admin.aclose()


if __name__ == "__main__":
    asyncio.run(verify())
