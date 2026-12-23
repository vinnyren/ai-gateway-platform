"""结算相关测试共用的建数据助手：价目表、客户组织（带充值）、Valkey 副本、预扣、结算事件。"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts import ledger_store
from gw_contracts.billing_state import AccountState, BillingState, HoldRequest, ReserveResult
from gw_contracts.events import PrincipalKind, UsageEvent, UsageTokens
from gw_domain.ledger import Account, top_up

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _rule(input_: int, output: int) -> dict[str, Any]:
    return {"currency": "CNY", "input": input_, "output": output}


def _book(ratio_ppm: int) -> dict[str, Any]:
    """chat 基准成本 1 元 / 2 元每百万 token；standard 等级 ×1，vip ×0.5。"""
    return {
        "fx_rates": {},
        "tiers": {"standard": 1_000_000, "vip": 500_000},
        "models": {"chat": {"base_cost": _rule(1_000_000, 2_000_000), "ratio_ppm": ratio_ppm}},
        "channels": {"chan-1": {"model": "chat", "cost": _rule(500_000, 1_000_000)}},
        "exclusive": {},
    }


async def _publish_book(
    pg: AsyncEngine,
    version: int,
    ratio_ppm: int,
    at: datetime,
    *,
    content: dict[str, Any] | None = None,
) -> None:
    approval = uuid.uuid4()
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO approval (id, type, target_type, target_id, payload, reason,"
                " status, maker, checker) VALUES (:id, 'price_book_publish', 'price_book',"
                " 'price_book', '{}', 'r', 'applied', 'm', 'c')"
            ),
            {"id": approval},
        )
        await conn.execute(
            text(
                "INSERT INTO price_book (version, content, approval_id, maker, checker,"
                " published_at) VALUES (:v, CAST(:c AS jsonb), :a, 'm', 'c', :at)"
            ),
            {"v": version, "c": json.dumps(content or _book(ratio_ppm)), "a": approval, "at": at},
        )


async def _org(pg: AsyncEngine, paid: int, tier: str = "standard", credit: int = 0) -> str:
    org = uuid.uuid4()
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO customer_org (id, name, status, billing_mode, price_tier,"
                " credit_limit_micros, kyc_status) VALUES (:id, 'o', 'active', 'prepaid', :tier,"
                " :credit, 'verified')"
            ),
            {"id": org, "tier": tier, "credit": credit},
        )
        if paid:
            await ledger_store.post(
                conn,
                top_up(org, paid, Account.CLEARING_ALIPAY),
                kind="top_up",
                idempotency_key=f"pay:{org}",
                actor="test",
                customer_org_id=org,
            )
    return str(org)


async def _sync(pg: AsyncEngine, state: BillingState, org: str) -> None:
    async with pg.connect() as conn:
        b = await ledger_store.balances(conn, uuid.UUID(org))
    await state.resync(org, AccountState("active", b.gifted_micros, b.paid_micros, 0, 0))


async def _hold(state: BillingState, org: str, amount: int, version: int, tier: str) -> str:
    hold_id = uuid.uuid4().hex
    request = HoldRequest(hold_id, org, "call", "tok", version, tier, amount, 600)
    assert await state.reserve(request) is ReserveResult.OK
    return hold_id


def _event(org: str, hold_id: str | None, **overrides: Any) -> UsageEvent:
    fields: dict[str, Any] = {
        "call_id": f"call-{uuid.uuid4().hex[:6]}",
        "principal_kind": PrincipalKind.CUSTOMER_ORG,
        "principal_id": org,
        "token_id": "tok",
        "model": "chat",
        "channel_id": "chan-1",
        # 1000 输入 + 500 输出
        "usage": UsageTokens(input_tokens=1000, output_tokens=500),
        "response_cost": 0.0011,
        "succeeded": True,
        "occurred_at": T0 + timedelta(days=1),
        "hold_id": hold_id,
    }
    return UsageEvent.model_validate(fields | overrides)


async def _records(pg: AsyncEngine, org: str) -> list[Any]:
    async with pg.connect() as conn:
        return list(
            await conn.execute(
                text(
                    "SELECT bill_micros, cost_micros, price_version, price_tier, unpriced,"
                    " ledger_txn_id FROM usage_record WHERE customer_org_id = :o"
                ),
                {"o": uuid.UUID(org)},
            )
        )


async def _paid(pg: AsyncEngine, org: str) -> int:
    async with pg.connect() as conn:
        return (await ledger_store.balances(conn, uuid.UUID(org))).paid_micros


async def _token(pg: AsyncEngine, org: str) -> str:
    member, token = uuid.uuid4(), uuid.uuid4()
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO member (id, customer_org_id, idp_subject, display_name, role, status)"
                " VALUES (:m, :o, :s, 'm', 'org_admin', 'active')"
            ),
            {"m": member, "o": uuid.UUID(org), "s": f"sub-{member}"},
        )
        await conn.execute(
            text(
                "INSERT INTO api_token (id, customer_org_id, member_id, alias, models, status,"
                " litellm_key_hash) VALUES (:t, :o, :m, 'a', '{}', 'ACTIVE', :h)"
            ),
            {"t": token, "o": uuid.UUID(org), "m": member, "h": f"hash-{token}"},
        )
    return str(token)
