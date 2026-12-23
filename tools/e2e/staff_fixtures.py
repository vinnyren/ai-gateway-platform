"""仅供 tools/e2e/harness.py 挂载。用独立测试库预置员工侧待处理业务。"""

from __future__ import annotations

import base64
import secrets
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from fastapi import FastAPI
from probe_fixtures import mount_probe_fixtures
from sqlalchemy import text

from gw_contracts.content_archive import ContentKeyStore, KeyRing, ObjectStore, record_key, seal
from gw_contracts.events import ContentRecord, PrincipalKind
from gw_domain.identity import resident_id_check
from gw_domain.statements import Period
from portal_api import audit, budget_guard, credit, ledger
from portal_api.content import ContentArchive
from portal_api.models import BudgetPeriod, CustomerOrg, Department

Headers = Callable[[str, str], dict[str, str]]
Kind = Literal[
    "customer",
    "directory",
    "kyc",
    "failed-call",
    "supplier-day",
    "payments",
    "statement",
    "report",
    "cost-report",
    "budget",
    "governance",
    "governance-split",
    "audit",
    "accounts",
    "employees",
]


class MemoryObjects(ObjectStore):
    """测试台仅用到回单与内容对象的读写。"""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, body: bytes) -> None:
        self.objects[key] = body

    async def get(self, key: str) -> bytes | None:
        return self.objects.get(key)

    async def delete(self, keys: Iterable[str]) -> int:
        return sum(self.objects.pop(key, None) is not None for key in keys)


async def _report(app: FastAPI, dept: str, tag: str, *, with_details: bool) -> dict[str, str]:
    """按 worker 的契约写入一条加密内容和一条历史日汇总。"""
    async with app.state.sessionmaker() as session:
        if app.state.content is None:
            kek = KeyRing.parse("k1:" + base64.b64encode(secrets.token_bytes(32)).decode())
            app.state.content = ContentArchive(ContentKeyStore(session.bind, kek), MemoryObjects())
    archive: ContentArchive = app.state.content
    now = datetime.now(UTC)
    record = ContentRecord(
        call_id=f"content-{tag}",
        principal_kind=PrincipalKind.DEPARTMENT,
        principal_id=dept,
        token_id="test-token",
        model="e2e-chat",
        succeeded=True,
        occurred_at=now,
        request=[{"role": "user", "content": f"问题-{tag}"}],
        response={"choices": [{"message": {"content": f"回答-{tag}"}}]},
    )
    key = record_key(record)
    dek = await archive.keys.data_key(record.principal_kind, dept, now.date(), create=True)
    assert dek is not None
    await archive.objects.put(key, seal(dek, key, record))
    day = (now.date() - timedelta(days=40)).isoformat()
    # 历史汇总缺报与可下钻明细是两种独立账期，缺报用例必须保留未知状态。
    if with_details:
        await app.state.clickhouse.insert(
            "usage_event",
            [
                {
                    "call_id": f"showback-{tag}-{i}",
                    "occurred_at": day + " 04:00:00.000",
                    "principal_kind": "department",
                    "principal_id": dept,
                    "token_id": "test-token",
                    "model": "e2e-chat",
                    "channel_id": "test-channel",
                    "input_tokens": 41,
                    "output_tokens": 15,
                    "cost_micros": 500000,
                    "cost_reported": True,
                    "succeeded": i > 0,
                    "schema_version": 1,
                    "usage_source": "reported",
                }
                for i in range(3)
            ],
        )
    await app.state.clickhouse.insert(
        "usage_daily",
        [
            {
                "day": day,
                "principal_kind": "department",
                "principal_id": dept,
                "project_id": "",
                "employee_id": "",
                "token_id": "test-token",
                "model": "e2e-chat",
                "channel_id": "test-channel",
                "calls": 3,
                "cost_missing_calls": 0 if with_details else None,
                "failed_calls": 1,
                "input_tokens": 123,
                "output_tokens": 45,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "reasoning_tokens": 0,
                "cost_micros": 1_500_000,
                "computed_at": now.strftime("%Y-%m-%d %H:%M:%S.000"),
            }
        ],
    )
    return {"day": day, "call_date": now.date().isoformat(), "call_id": record.call_id}


async def _statement(app: FastAPI, org_id: str) -> dict[str, str]:
    async with app.state.sessionmaker() as session, session.begin():
        org = await session.get(CustomerOrg, uuid.UUID(org_id))
        await ledger.consume(
            session, org, 123_450_000, idempotency_key=f"usage:{org_id}", actor="e2e"
        )
    period = Period.of(credit.today_bj())
    result = await credit.issue_statements(
        app.state.sessionmaker, period, period.end + timedelta(hours=1)
    )
    assert org_id in result.issued
    return {"until": (credit.today_bj() + timedelta(days=60)).isoformat()}


async def _seed(
    app: FastAPI, client: httpx.AsyncClient, headers: Headers, kind: Kind
) -> dict[str, str]:
    tag = uuid.uuid4().hex[:10]
    data = {"tag": tag}
    if kind == "audit":
        async with app.state.sessionmaker() as session, session.begin():
            for n in range(51):
                await audit.append(
                    session, audit.Actor(tag, "staff"), "fixture.read", "fixture", f"{tag}-{n:02}"
                )
        return data
    if kind == "accounts":
        for n in range(32):
            response = await client.get("/me", headers=headers("staff", f"staff-{tag}-{n:02}"))
            response.raise_for_status()
        return data

    async def post(path: str, who: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        realm = "customer" if who.startswith("customer-") else "staff"
        response = await client.post(path, json=payload, headers=headers(realm, who))
        if not response.is_success:
            raise RuntimeError(f"fixture {path}: {response.status_code} {response.text}")
        return dict(response.json()) if response.content else {}

    if kind == "budget":
        name = f"预算核查组-{tag}"
        dept = await post("/departments", "admin", {"name": name})
        async with app.state.sessionmaker() as session, session.begin():
            department = await session.get(Department, uuid.UUID(dept["id"]))
            department.budget_period = BudgetPeriod.DAILY
            department.budget_micros = 10_000_000
        tz = app.state.settings.report_timezone
        today = budget_guard.local_today(tz)
        await app.state.clickhouse.insert(
            "usage_daily",
            [
                {
                    "day": today.isoformat(),
                    "principal_kind": "department",
                    "principal_id": dept["id"],
                    "token_id": "budget-token",
                    "model": "e2e-chat",
                    "channel_id": "test-channel",
                    "calls": 3,
                    "cost_micros": 1_500_000,
                    "cost_missing_calls": 2,
                    "computed_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.000"),
                }
            ],
        )
        await budget_guard.enforce(
            app.state.sessionmaker, app.state.litellm, app.state.clickhouse, today, tz
        )
        return data | {"dept": name}
    if kind == "employees":
        dept = await post("/departments", "admin", {"name": f"员工部-{tag}"})
        for n in range(32):
            name = f"emp-{tag}-{n:02}"
            await post(
                f"/departments/{dept['id']}/employees",
                "admin",
                {"display_name": name, "idp_subject": name},
            )
        return data
    if kind in {"governance", "governance-split"}:
        # 隔离已复核或已有异议的月份，重复运行也无需覆盖历史数据。
        used = await app.state.clickhouse.query(
            "SELECT DISTINCT toYYYYMM(day) AS month FROM usage_daily FINAL"
        )
        occupied = {int(r["month"]) for r in used}
        month = next(
            f"{year}-{m:02}"
            for year in range(2001, 2025)
            for m in range(1, 13)
            if year * 100 + m not in occupied
        )
        groups = (
            [("甲", 60_000_000), ("乙", 40_000_000)]
            if kind == "governance-split"
            else [("", 1_500_000)]
        )
        rows = []
        for suffix, amount in groups:
            name = f"分摊部{suffix}-{tag}"
            dept = await post("/departments", "admin", {"name": name})
            project = await post(
                f"/departments/{dept['id']}/projects", "admin", {"name": f"示例项目-{tag}"}
            )
            rows.append(
                {
                    "day": month + "-01",
                    "principal_kind": "department",
                    "principal_id": dept["id"],
                    "project_id": project["id"],
                    "token_id": "test-token",
                    "model": "e2e-chat",
                    "channel_id": "test-channel" + suffix,
                    "calls": 2,
                    "cost_micros": amount,
                    "cost_missing_calls": 0,
                    "computed_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.000"),
                }
            )
        await app.state.clickhouse.insert("usage_daily", rows)
        return data | {"dept": name, "dept_id": dept["id"], "month": month}
    if kind in {"report", "cost-report"}:
        name = f"报表部-{tag}"
        dept = await post("/departments", "admin", {"name": name})
        return (
            data
            | {"dept": name}
            | await _report(app, dept["id"], tag, with_details=kind == "cost-report")
        )

    owner = f"customer-{tag}"
    org = await post("/customer-orgs", owner, {"org_name": f"示例-{tag}", "display_name": tag})
    data["org"] = org["id"]
    base = f"/customer-orgs/{org['id']}"
    # 本地校验通过的合成号码；沙箱核验超时会转为人工审核。
    birth = datetime(1960, 1, 1, tzinfo=UTC) + timedelta(days=secrets.randbelow(14600))
    body = f"110105{birth:%Y%m%d}{secrets.randbelow(999) + 1:03}"
    data["identity"] = body + resident_id_check(body)
    await post(
        f"{base}/kyc",
        owner,
        {
            "subject_type": "individual",
            "name": "模拟超时" if kind == "kyc" else "模拟用户",
            "id_number": data["identity"],
        },
    )
    if kind == "directory":
        async with app.state.sessionmaker.begin() as db:
            db.add_all(CustomerOrg(name=f"翻页-{tag}-{n:02}") for n in range(51))
        return data
    if kind == "kyc":
        return data
    await post(f"{base}/open", "ops")
    if kind == "failed-call":
        async with app.state.sessionmaker.begin() as db:
            await db.execute(
                text("""
                INSERT INTO usage_record(settle_key,call_id,customer_org_id,token_id,model,
                    channel_id,usage,usage_source,succeeded,price_tier,bill_micros,occurred_at)
                SELECT 'usage:'||:tag||n,:tag||n,:org,'test-'||n,'e2e-chat','mock-sla',
                    '{}','reported',n=3,'standard',0,now()-(4-n)*interval '2 minutes'
                FROM generate_series(1,3) n
            """),
                {"tag": tag, "org": uuid.UUID(org["id"])},
            )
        return data | {"failed_call": tag + "1"}
    if kind == "customer":
        await post(
            f"{base}/members",
            owner,
            {"idp_subject": f"sub-{tag}", "display_name": f"成员-{tag}"},
        )
        await post(f"{base}/tokens", owner, {"alias": f"key-{tag}"})
        phone = f"139{secrets.randbelow(10**8):08}"
        data["masked"] = f"139****{phone[-4:]}"
        await post(f"{base}/contact-phone/code", owner, {"phone": phone})
        async with app.state.sessionmaker() as session, session.begin():
            await session.execute(
                text(
                    "INSERT INTO moderation_event (event_id, call_id, customer_org_id, token_id,"
                    " model, stage, labels, provider, occurred_at) VALUES (:tag, :tag, :org, 't',"
                    " 'e2e-chat', 'output', ARRAY['e2e'], 'keyword', now())"
                ),
                {"tag": tag, "org": uuid.UUID(org["id"])},
            )
    if kind in {"statement", "supplier-day"}:
        req = await post(
            f"{base}/credit-requests",
            "ops",
            {"credit_limit_micros": 1_000_000_000, "payment_terms_days": 10, "reason": tag},
        )
        await post(f"/approvals/{req['id']}/approve", "finance", {})
        if kind == "supplier-day":
            day = credit.today_bj() - timedelta(days=1)
            async with app.state.sessionmaker.begin() as db:
                entity = await db.get(CustomerOrg, uuid.UUID(org["id"]))
                await ledger.consume(db, entity, 1700, idempotency_key="usage:" + tag, actor="e2e")
                await db.execute(
                    text("""
                INSERT INTO usage_record(settle_key,call_id,customer_org_id,token_id,model,
                    channel_id,usage,usage_source,succeeded,price_tier,bill_micros,
                    cost_micros,ledger_txn_id,occurred_at,created_at)
                SELECT idempotency_key,:tag,customer_org_id,'test','e2e-chat','local-service',
                    '{}','reported',true,'standard',1700,1200,id,
                    now()-interval '1 day',now()-interval '1 day'
                FROM ledger_txn WHERE idempotency_key=:ref
                """),
                    {"tag": tag, "ref": "usage:" + tag},
                )
            return data | {"day": day.isoformat(), "call": tag}
        return data | await _statement(app, org["id"])
    if kind == "payments":
        for index in range(2):
            order = await post(
                f"{base}/bank-transfers",
                owner,
                {
                    "amount_micros": (50 + index) * 1_000_000,
                    "payer_note": f"回单-{tag}",
                    "voucher": {
                        "filename": "voucher.png",
                        "content_type": "image/png",
                        "data_base64": base64.b64encode(b"\x89PNG e2e").decode(),
                    },
                },
            )
            data[f"bank{index}"] = order["out_trade_no"]
        created = await post(
            f"{base}/payment-orders", owner, {"channel": "sandbox", "amount_micros": 100_000_000}
        )
        no = created["order"]["out_trade_no"]
        await post(f"/payments/sandbox/orders/{no}/pay", owner, {})
        for index in range(2):
            await post(
                f"{base}/refund-requests",
                owner,
                {
                    "route": "bank_transfer",
                    "amount_micros": (10 + index) * 1_000_000,
                    "bank_account": {
                        "account_name": "示例",
                        "account_no": "0000000000000000",
                        "bank_name": "测试银行",
                    },
                    "reason": f"退-{tag}-{index}",
                },
            )
    return data


def mount_staff_fixtures(app: FastAPI, headers: Headers) -> None:
    from demo_lens import mount_gateway_fixtures

    mount_gateway_fixtures(app, headers)
    mount_probe_fixtures(app, headers)

    @app.post("/e2e/staff/insight-pages", include_in_schema=False)
    async def insight_pages() -> None:
        await app.state.clickhouse.insert(
            "usage_event",
            [
                dict(
                    call_id=str(uuid.uuid4()),
                    principal_kind="department",
                    principal_id="test",
                    channel_id=f"segment-{i:02d}",
                    model="paging-fixture",
                    input_tokens=50,
                    succeeded=True,
                    occurred_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                )
                for i in range(12)
            ],
        )

    @app.post("/e2e/staff/unmetered/{channel}", include_in_schema=False)
    async def unmetered(channel: str) -> None:
        from datetime import UTC, datetime
        from uuid import uuid4

        await app.state.clickhouse.insert(
            "request_trace",
            [
                dict(
                    kind="attempt",
                    request_id=str(uuid4()),
                    attempt_id=str(uuid4()),
                    channel_id=channel,
                    model="health-fixture",
                    succeeded=False,
                    sequence=1,
                    stage="upstream",
                    error_code="timeout",
                    occurred_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                )
                for _ in range(9)
            ],
        )

    @app.post("/e2e/staff/fixtures/{kind}", include_in_schema=False)
    async def fixtures(kind: Kind) -> dict[str, str]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://e2e/api/v1"
        ) as client:
            return await _seed(app, client, headers, kind)
