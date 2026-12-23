"""仅在本地临时代理运行，测试管理端原生资源、护栏、服务密钥的回读。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import HTTPException

from gw_contracts.litellm_admin import LiteLLMAdmin, LiteLLMAdminError
from portal_api import gateway_resources as gw
from portal_api.api.key_policy_routes import _read
from portal_api.models import ApiToken


async def verify() -> None:
    url = os.environ["LITELLM_CONTRACT_URL"]
    model_name = os.environ.get("LITELLM_CONTRACT_MODEL", "mock-chat")
    if model_name.startswith(("exp/", "probe/")):
        raise SystemExit("合约测试禁止使用个人套餐")
    if urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("仅支持本机测试代理")
    admin = LiteLLMAdmin.create(url, os.environ["LITELLM_CONTRACT_KEY"])
    uid = uuid4()
    base = "probe_" + uid.hex[:8]
    targets = {
        name + ".contract": "https://upstream.invalid/" + name for name in ("mcp", "pass", "agent")
    }
    live: list[tuple[gw.ResourceSpec, gw.ResourceOut]] = []
    try:
        specs = [
            gw.ResourceSpec(family="guard", name=base, terms=["synthetic_block"]),
            gw.ResourceSpec(family="pass", name=base, target="pass.contract"),
            gw.ResourceSpec(family="agent", name=base, target="agent.contract", description="demo"),
            gw.ResourceSpec(family="mcp", name=base, target="mcp.contract", tools=["search"]),
            gw.ResourceSpec(family="toolset", name=base, tools=["search"]),
        ]
        specs.append(
            gw.ResourceSpec(family="policy", name=base, guards=["gw_" + base], description="review")
        )
        targets.update(
            {
                "guard.check": "https://upstream.invalid/analyzer",
                "guard.mask": "https://upstream.invalid/anonymize",
            }
        )
        for provider in ("presidio", "generic_guardrail_api", "llm_as_a_judge"):
            specs.append(
                gw.ResourceSpec(
                    family="guard",
                    name=provider + "_" + base,
                    provider=provider,
                    terms=["EMAIL_ADDRESS"],
                    action="MASK",
                    description="Review the consistency of the answer",
                    judge=model_name,
                    target="guard.check",
                    anonymizer="guard.mask",
                )
            )
        for spec in specs:
            if spec.family == "toolset":
                spec.target = live[-1][1].identifier
            await gw.project(admin, spec, gw.payload(spec, targets), None)
            obj = next(
                row
                for row in await gw.rows(admin, spec.family, gw.payload(spec, targets))
                if row.name.endswith(base)
            )
            live.append((spec, obj))
            print("created", spec.family, obj.summary)
            assert obj._verified, spec.family
            if spec.family == "policy" or spec.provider != "litellm_content_filter":
                continue
            spec.description = "edited"
            spec.rpm = 56
            spec.terms = ["contract_block"]
            spec.unit_cost = 0.05
            await gw.project(admin, spec, gw.payload(spec, targets), obj)
            changed = next(
                row
                for row in await gw.rows(admin, spec.family, gw.payload(spec, targets))
                if row.name.endswith(base)
            )
            assert changed._verified, spec.family
            assert changed.identifier == obj.identifier and changed.revision != obj.revision
            print("updated", spec.family, changed.summary)
            if spec.family == "guard":
                try:
                    await admin._call(
                        "POST",
                        "/guardrails/apply_guardrail",
                        json={
                            "guardrail_name": obj.name,
                            "text": "contract_block",
                            "input_type": "request",
                        },
                    )
                except LiteLLMAdminError as exc:
                    assert exc.status == 400 and "content blocked" in exc.body.lower()
                else:
                    raise AssertionError("未拦截关键词")
        print("create team")
        await admin.ensure_team(str(uid), base)
        print("create key")
        k = await admin.generate_key(
            str(uid),
            str(uid),
            models=[model_name],
            metadata={"service_account_id": str(uid)},
            expires_in_s=300,
        )
        try:
            token = ApiToken(id=uid, litellm_key_hash=k.key_hash)
            async with httpx.AsyncClient(
                base_url=url, headers={"Authorization": "Bearer " + k.plaintext}
            ) as consumer:
                body = {"model": model_name, "messages": [{"role": "user", "content": "ping"}]}
                meta = {
                    "token_id": str(uid),
                    "service_account_id": str(uid),
                    "kind": "internal",
                    "department_id": str(uid),
                }
                for expired in (True, False):
                    extras = {
                        "base": 2,
                        "amount": 1,
                        "ceiling": 3,
                        "until": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
                    }
                    await admin._call(
                        "POST",
                        "/key/update",
                        json={
                            "key": k.key_hash,
                            "max_budget": 3 if expired else 2,
                            "budget_duration": "1d",
                            "metadata": dict(meta, portal_policy=extras if expired else {}),
                        },
                    )
                    reply = await consumer.post("/v1/chat/completions", json=body)
                    print("grant probe", expired, reply.status_code)
                    assert reply.status_code == (429 if expired else 200)
            print("read key")
            first = await _read(admin, token)
            await admin._call(
                "POST",
                "/key/update",
                json=dict(
                    key=k.key_hash,
                    blocked=True,
                    metadata={
                        "service_account_id": str(uid),
                        "portal_policy": {"tags": ["contract"]},
                    },
                    rpm_limit=12,
                    budget_duration="1d",
                    max_budget=2,
                    aliases={"test": model_name},
                ),
            )
            changed_key = await _read(admin, token)
            print("key", changed_key.values)
            assert (
                changed_key.revision != first.revision
                and changed_key.values.blocked
                and changed_key.values.daily == 2
                and changed_key.values.tags == ["contract"]
                and changed_key.values.aliases == {"test": model_name}
            )
        finally:
            await admin.delete_keys([k.key_hash])
    finally:
        try:
            for spec, obj in reversed(live):
                print("retiring", spec.family)
                await gw.project(admin, spec, {}, obj, delete=True)
                assert all(
                    row.identifier != obj.identifier for row in await gw.rows(admin, spec.family)
                )
                print("deleted", spec.family)
        finally:
            await admin.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(verify())
    except HTTPException as error:
        raise SystemExit(error.detail) from None
    except LiteLLMAdminError as error:
        raise SystemExit(f"网关拒绝操作 {error.status}") from None
