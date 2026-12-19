"""本地测试台的客户数据。仅挂载在 harness，号码和通知均为模拟数据。"""

import csv
import io
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from sqlalchemy import select
from staff_fixtures import Headers

from gw_domain.identity import credit_code_check
from gw_sms.providers.memory import MemorySms
from portal_api.models import ApiToken, UsageRecord


def mount_customer_fixtures(app: FastAPI, headers: Headers) -> None:
    @app.get("/e2e/customer/inbox/{phone}", include_in_schema=False)
    async def inbox(phone: str) -> dict[str, str]:
        # 只查看测试台的内存收件箱，不绕过实际验证码校验。
        for provider in app.state.sms.gateway.blends():
            if isinstance(provider, MemorySms):
                for sms in reversed(provider.sent):
                    if sms.template_id == "verify_code" and sms.phones == (phone,):
                        return {"code": sms.params["code"]}
        raise HTTPException(404, "no test message")

    @app.get("/e2e/customer/enterprise", include_in_schema=False)
    async def enterprise() -> dict[str, str]:
        body = f"91110108{secrets.randbelow(10**9):09}"
        return {"number": body + credit_code_check(body)}

    @app.post("/e2e/customer/products", include_in_schema=False)
    async def products() -> dict[str, str]:
        """走发布审批、发码、导出流程，为客户预置一份独立套餐和一张兑换码。"""
        tag = uuid.uuid4().hex[:10]
        plan = {
            "code": f"pack-{tag}",
            "name": f"测试月包-{tag}",
            "price_micros": 30_000_000,
            "duration_days": 30,
            "buckets": [
                {"models": ["e2e-chat"], "unit": "requests", "limit": 100, "window": "daily"}
            ],
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://e2e/api/v1"
        ) as client:
            ops = headers("staff", "ops")

            async def publish(path: str, data: dict[str, Any]) -> str:
                request = await client.post(path, headers=ops, json=data | {"reason": tag})
                request.raise_for_status()
                approval = request.json()
                approved = await client.post(
                    f"/approvals/{approval['id']}/approve",
                    headers=headers("staff", "finance"),
                    json={},
                )
                approved.raise_for_status()
                return str(approval["target_id"])

            await publish("/plans/publish-requests", {"plan": plan})
            batch = await publish(
                "/redeem-batches/requests",
                {
                    "fund_nature": "gifted",
                    "face_value_micros": 100_000_000,
                    "quantity": 1,
                    "expires_at": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                    "memo": tag,
                },
            )
            export = await client.post(f"/redeem-batches/{batch}/export", headers=ops)
            export.raise_for_status()
            code = next(csv.DictReader(io.StringIO(export.text)))["code"]
            return {"plan": str(plan["name"]), "code": code}

    @app.post("/e2e/customer/usage/{org}", include_in_schema=False)
    async def usage(org: uuid.UUID) -> dict[str, int]:
        """仅预置查询数据，不产生真实模型流量。第 51 条较旧记录用来检查分页边界。"""
        now = datetime.now(UTC)
        async with app.state.sessionmaker() as session, session.begin():
            token = await session.scalar(select(ApiToken.id).where(ApiToken.customer_org_id == org))
            if token is None:
                raise HTTPException(404, "test token missing")
            for i in range(51):
                hold = uuid.uuid4().hex
                session.add(
                    UsageRecord(
                        settle_key=f"usage:{hold}",
                        hold_id=hold,
                        call_id=f"click-{hold}",
                        customer_org_id=org,
                        token_id=str(token),
                        model="old-only" if i == 0 else ("alpha" if i <= 30 else "beta"),
                        channel_id="e2e-simulated",
                        usage={
                            "input_tokens": 1000,
                            "cache_read_tokens": 50,
                            "output_tokens": 120,
                            "reasoning_tokens": 10,
                        },
                        usage_source="estimated" if i == 49 else "upstream",
                        succeeded=i != 48,
                        price_tier="standard",
                        bill_micros=0 if i == 50 else 100_000,
                        plan_field="day" if i == 50 else None,
                        plan_units=1 if i == 50 else 0,
                        occurred_at=now - timedelta(seconds=51 - i),
                    )
                )
        return {"count": 51}
