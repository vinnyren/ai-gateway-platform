"""计费回归（方案第 10 章 P2 出口「计费回归 20 笔零差」，测试矩阵「≥20 笔人工核算金标准」）。

金标准在 golden/billing_regression.json，期望值全部手算，
过程见 docs/drills/P2-billing-regression.md。
每笔走真实结算链路：OpenAI 形状的 usage 经 normalize_usage 归一化 → 预扣（Valkey）→ Settler 复算
售价与成本 → PG 账本入账 → Valkey 退差。逐笔核对售价、成本、账本三个余额，以及 Valkey 镜像与 PG
一致；任何一笔、任何一项有差即失败，并列出全部差异。

改价目规则或取整口径时，先改手算文档再改期望值；不得用被测代码的输出回填期望值。
"""

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import redis.asyncio as redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from gw_contracts import ledger_store
from gw_contracts.billing_state import AccountState, BillingState, HoldRequest, ReserveResult
from gw_contracts.events import PrincipalKind, UsageEvent, normalize_usage
from gw_domain.ledger import Account, gift, top_up
from portal_worker.settlement import Settler

GOLDEN = json.loads((Path(__file__).parent / "golden" / "billing_regression.json").read_text())
DEFAULT_AT = "2026-12-02T00:00:00+00:00"


async def _publish(pg: AsyncEngine) -> None:
    async with pg.begin() as conn:
        for version, book in sorted(GOLDEN["books"].items(), key=lambda kv: int(kv[0])):
            approval = uuid.uuid4()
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
                {
                    "v": int(version),
                    "c": json.dumps(book["content"]),
                    "a": approval,
                    "at": datetime.fromisoformat(book["published_at"]),
                },
            )


async def _org(pg: AsyncEngine, spec: dict[str, Any]) -> uuid.UUID:
    org = uuid.UUID(GOLDEN["orgs"][spec["key"]]) if "key" in spec else uuid.uuid4()
    credit = spec.get("credit", 0)
    async with pg.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO customer_org (id, name, status, billing_mode, price_tier,"
                " credit_limit_micros, kyc_status) VALUES (:id, 'golden', 'active', :mode,"
                " :tier, :credit, 'verified')"
            ),
            {
                "id": org,
                "tier": spec["tier"],
                "credit": credit,
                "mode": "postpaid" if credit else "prepaid",
            },
        )
        if spec.get("paid"):
            await ledger_store.post(
                conn,
                top_up(org, spec["paid"], Account.CLEARING_ALIPAY),
                kind="top_up",
                idempotency_key=f"pay:{org}",
                actor="golden",
                customer_org_id=org,
            )
        if spec.get("gifted"):
            await ledger_store.post(
                conn,
                gift(org, spec["gifted"]),
                kind="gift",
                idempotency_key=f"gift:{org}",
                actor="golden",
                customer_org_id=org,
            )
    return org


async def _balances(pg: AsyncEngine, org: uuid.UUID) -> Any:
    async with pg.connect() as conn:
        return await ledger_store.balances(conn, org)


async def _record(pg: AsyncEngine, org: uuid.UUID) -> Any:
    async with pg.connect() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT bill_micros, cost_micros, unpriced FROM usage_record"
                    " WHERE customer_org_id = :o"
                ),
                {"o": org},
            )
        ).one()


async def test_golden_cases_settle_with_zero_difference(
    portal_db: AsyncEngine, valkey: "redis.Redis"
) -> None:
    assert len(GOLDEN["cases"]) >= 20
    await _publish(portal_db)
    state = BillingState(valkey)
    settler = Settler(portal_db, valkey)
    diffs: list[str] = []

    for case in GOLDEN["cases"]:
        spec, want = case["org"], case["expected"]
        org = await _org(portal_db, spec)
        credit = spec.get("credit", 0)
        start = await _balances(portal_db, org)
        await state.resync(
            str(org),
            AccountState(
                "active",
                start.gifted_micros,
                start.paid_micros,
                credit - start.receivable_micros,
                credit,
            ),
        )
        hold_id: str | None = None
        if case["hold"] is not None:
            hold = case["hold"]
            hold_id = uuid.uuid4().hex
            request = HoldRequest(
                hold_id,
                str(org),
                case["id"],
                "tok",
                hold["version"],
                hold["tier"],
                hold["amount"],
                600,
            )
            assert await state.reserve(request) is ReserveResult.OK, case["id"]
        event = UsageEvent(
            call_id=f"golden-{case['id']}",
            principal_kind=PrincipalKind.CUSTOMER_ORG,
            principal_id=str(org),
            token_id="tok",
            model=case["model"],
            channel_id=case["channel"],
            usage=normalize_usage(case["usage"]),
            response_cost=case.get("response_cost"),
            succeeded=case.get("succeeded", True),
            occurred_at=datetime.fromisoformat(case.get("occurred_at", DEFAULT_AT)),
            hold_id=hold_id or f"released-{case['id']}",
        )
        settled = await settler.settle(event)
        assert settled is not None, case["id"]

        record = await _record(portal_db, org)
        after = await _balances(portal_db, org)
        account = await state.account(str(org))
        got = {
            "bill": record.bill_micros,
            "cost": record.cost_micros,
            "paid": after.paid_micros,
            "gifted": after.gifted_micros,
            "receivable": after.receivable_micros,
        }
        for field, expected in want.items():
            if got[field] != expected:
                diffs.append(f"{case['id']} {field}: expected {expected}, got {got[field]}")
        if settled.bill_micros != record.bill_micros:
            diffs.append(f"{case['id']} settled bill {settled.bill_micros} != record")
        # Valkey 镜像与 PG 账本零差（网关下一次预扣看到的余额）
        if case["hold"] is not None:
            assert account is not None
            mirror = {
                "gifted": account["gifted"],
                "paid": account["paid"],
                "credit": account["credit"],
            }
            ledger = {
                "gifted": after.gifted_micros,
                "paid": after.paid_micros,
                "credit": credit - after.receivable_micros,
            }
            if mirror != ledger:
                diffs.append(f"{case['id']} valkey {mirror} != ledger {ledger}")
            if await state.hold(hold_id or "") is not None:
                diffs.append(f"{case['id']} hold not released")

    assert diffs == [], "\n".join(diffs)
