"""授信、月结账单、核销与逾期停用（方案 5.9、7.4）。"""

import io
import uuid
from datetime import UTC, datetime, time, timedelta

import httpx
from openpyxl import load_workbook
from portal_fakes import FakeIdP
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.plans import BILLING_TZ
from gw_domain.statements import Period
from portal_api import credit, ledger
from portal_api.models import CustomerOrg, CustomerOrgStatus, UsageRecord

MAKER = ("ops-1", ["operations"])


async def _org(
    client: httpx.AsyncClient,
    idp: FakeIdP,
    sessionmaker: async_sessionmaker[AsyncSession],
    sub: str,
    credit_micros: int,
) -> str:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub),
    )
    assert r.status_code == 201, r.text
    org_id: str = r.json()["id"]
    request = await client.post(
        f"/api/v1/customer-orgs/{org_id}/credit-requests",
        json={"credit_limit_micros": credit_micros, "payment_terms_days": 10, "reason": "合同"},
        headers=idp.headers(*MAKER),
    )
    assert request.status_code == 201, request.text
    r = await client.post(
        f"/api/v1/approvals/{request.json()['id']}/approve",
        json={},
        headers=idp.headers("fin-1", ["finance"]),
    )
    assert r.status_code == 200, r.text
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE customer_org SET status = :s WHERE id = :id"),
            {"s": CustomerOrgStatus.ACTIVE.value, "id": uuid.UUID(org_id)},
        )
    return org_id


async def _consume(
    sessionmaker: async_sessionmaker[AsyncSession], org_id: str, amount: int
) -> None:
    async with sessionmaker() as session, session.begin():
        org = await session.get(CustomerOrg, uuid.UUID(org_id))
        assert org is not None
        await ledger.consume(
            session, org, amount, idempotency_key=f"usage:{uuid.uuid4()}", actor="test"
        )


async def _make_overdue(sessionmaker: async_sessionmaker[AsyncSession], org_id: str) -> None:
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text(
                "UPDATE monthly_statement SET due_date = due_date - 60 WHERE customer_org_id = :id"
            ),
            {"id": uuid.UUID(org_id)},
        )


async def _org_row(client: httpx.AsyncClient, idp: FakeIdP, org_id: str) -> dict[str, object]:
    r = await client.get(
        f"/api/v1/customer-orgs/{org_id}", headers=idp.headers("fin-r", ["finance"])
    )
    assert r.status_code == 200, r.text
    org: dict[str, object] = r.json()
    return org


async def _approve(
    client: httpx.AsyncClient, request: httpx.Response, checker: dict[str, str]
) -> httpx.Response:
    assert request.status_code == 201, request.text
    return await client.post(
        f"/api/v1/approvals/{request.json()['id']}/approve", json={}, headers=checker
    )


async def test_automatic_close_ignores_period_before_onboarding(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _org(client, idp, sessionmaker, "new-contract", 10_000_000)
    await _consume(sessionmaker, org_id, 1_000_000)
    period = Period.of(credit.today_bj())
    after = period.end + timedelta(hours=1)
    run = await credit.issue_statements(sessionmaker, period, after, scheduled=True)
    assert run.issued == [org_id]
    automatic = await credit.issue_statements(sessionmaker, period.previous, after, scheduled=True)
    assert not automatic.skipped and not automatic.issued
    manual = await credit.issue_statements(sessionmaker, period.previous, after)
    assert [s["customer_org_id"] for s in manual.skipped] == [org_id]


async def test_imported_receivables_predating_org_are_still_billed(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    org_id = await _org(client, idp, sessionmaker, "imported", 10_000_000)
    await _consume(sessionmaker, org_id, 2_000_000)
    period = Period.of(credit.today_bj())
    async with sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE customer_org SET created_at=:stamp WHERE id=:id"),
            {"stamp": period.end, "id": uuid.UUID(org_id)},
        )
    run = await credit.issue_statements(
        sessionmaker, period, period.end + timedelta(hours=1), scheduled=True
    )
    assert run.issued == [org_id] and not run.skipped


async def test_statement_settlement_and_overdue_suspension(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    fin1, fin2 = idp.headers("fin-1", ["finance"]), idp.headers("fin-2", ["finance"])
    r = await client.post(
        "/api/v1/customer-orgs/00000000-0000-0000-0000-000000000000/credit-requests",
        json={"credit_limit_micros": 1, "reason": "x"},
        headers=fin1,
    )
    assert r.status_code == 403  # 授信由运营（销售）发起
    org_id = await _org(client, idp, sessionmaker, "gus", 1_000_000_000)
    org = await _org_row(client, idp, org_id)
    assert (org["billing_mode"], org["credit_limit_micros"], org["payment_terms_days"]) == (
        "postpaid",
        1_000_000_000,
        10,
    )
    await _consume(sessionmaker, org_id, 123_456_789)
    async with sessionmaker() as session, session.begin():
        session.add(
            UsageRecord(
                settle_key="usage:h1",
                call_id="c1",
                customer_org_id=uuid.UUID(org_id),
                token_id="t1",
                model="chat",
                channel_id="chan-a",
                usage={"input_tokens": 1},
                usage_source="upstream",
                succeeded=True,
                price_tier="standard",
                bill_micros=123_456_789,
                occurred_at=datetime.now(UTC),
            )
        )

    period = Period.of(credit.today_bj())
    after = period.end + timedelta(hours=1)
    run = await credit.issue_statements(sessionmaker, period, after)
    assert run.issued == [org_id] and not run.skipped
    again = await credit.issue_statements(sessionmaker, period, after)
    assert again.issued == [] and not again.skipped  # 幂等
    late = await credit.issue_statements(sessionmaker, period.previous, after)
    assert [s["customer_org_id"] for s in late.skipped] == [org_id]  # 不能倒序补出

    gus = idp.customer_headers("gus")
    statements = (
        await client.get(f"/api/v1/customer-orgs/{org_id}/statements", headers=gus)
    ).json()
    assert len(statements) == 1
    statement = statements[0]
    assert (
        statement["charges_micros"],
        statement["total_micros"],
        statement["amount_due_micros"],
        statement["status"],
        statement["due_date"],
    ) == (
        123_456_789,
        123_456_789,
        123_450_000,  # 零头 6789 微元留到下期
        "issued",
        (period.issue_date + timedelta(days=10)).isoformat(),
    )
    r = await client.get(f"/api/v1/statements/{statement['id']}/export", headers=gus)
    assert r.status_code == 200
    book = load_workbook(io.BytesIO(r.content))
    rows = {row[0]: row[1] for row in book["账单"].iter_rows(values_only=True)}
    assert rows["应付（元）"] == 123.45 and rows["账期"] == str(period)
    summary = list(book["调用汇总"].iter_rows(values_only=True))
    assert summary[1:] == [("chat", 1, 123.456789)]
    # 明细过了留存期被清理后，账单仍按出账时的汇总导出
    async with sessionmaker() as session, session.begin():
        await session.execute(delete(UsageRecord))
    r = await client.get(f"/api/v1/statements/{statement['id']}/export", headers=gus)
    book = load_workbook(io.BytesIO(r.content))
    assert list(book["调用汇总"].iter_rows(values_only=True)) == summary
    stranger = idp.customer_headers("someone-else")
    preview = f"/api/v1/customer-orgs/{org_id}/statements/current/export"
    assert (await client.get(preview, headers=stranger)).status_code == 403
    current = await client.get(preview, headers=gus)
    assert current.status_code == 200 and "no-store" in current.headers["cache-control"]
    workbook = load_workbook(io.BytesIO(current.content))
    assert workbook.sheetnames == ["本月用量"]
    assert workbook.active["B2"].value == str(Period.of(credit.today_bj()))
    assert workbook.active.max_row == 5
    r = await client.get(f"/api/v1/statements/{statement['id']}/export", headers=stranger)
    assert r.status_code == 403

    # 逾期：宽限期由财务配置
    r = await client.put(
        "/api/v1/billing-settings/overdue-grace-days",
        json={"days": 5, "note": "收紧"},
        headers=fin1,
    )
    assert r.json() == {"days": 5}
    guard = await credit.overdue_guard(sessionmaker)
    assert guard.suspended == []  # 还没到期
    # 时钟只推进账期，不更改凭据有效期。相同日期反复巡检只产生一条提醒。
    from portal_api import billing_clock

    due = datetime.fromisoformat(statement["due_date"]).replace(tzinfo=BILLING_TZ)
    for days, phase in ((-2, "notice"), (0, "notice"), (1, "limited"), (5, "limited")):
        when = due + timedelta(days=days)
        override = billing_clock.as_of.set(when)
        try:
            for _ in range(2):
                assert not (await credit.overdue_guard(sessionmaker, when)).suspended
            rows = (
                await client.get(f"/api/v1/customer-orgs/{org_id}/statements", headers=gus)
            ).json()
            assert rows[0]["collection_stage"] == phase
            async with sessionmaker() as db:
                assert await credit.restrict_new_access(db, uuid.UUID(org_id)) is (days > 0)
            if days == 1:
                blocked = await client.post(
                    f"/api/v1/customer-orgs/{org_id}/tokens",
                    headers=gus,
                    json={"alias": "late-key", "models": []},
                )
                assert blocked.status_code == 409 and "暂停新签" in blocked.text
        finally:
            billing_clock.as_of.reset(override)
    async with sessionmaker() as db:
        counts = await db.execute(
            text("""
            SELECT kind,count(*) FROM customer_notification
            WHERE customer_org_id=:org AND kind IN ('statement_notice','statement_limited')
            GROUP BY kind
        """),
            {"org": uuid.UUID(org_id)},
        )
        assert {kind: total for kind, total in counts} == {
            "statement_notice": 1,
            "statement_limited": 1,
        }
    await _make_overdue(sessionmaker, org_id)
    guard = await credit.overdue_guard(sessionmaker)
    assert guard.suspended == [org_id]
    org = await _org_row(client, idp, org_id)
    assert (org["status"], org["credit_limit_micros"], org["suspended_credit_limit_micros"]) == (
        "overdue_suspended",
        0,
        1_000_000_000,
    )
    assert (await credit.overdue_guard(sessionmaker)).suspended == []  # 不重复停用
    r = await client.post(
        f"/api/v1/customer-orgs/{org_id}/credit-requests",
        json={"credit_limit_micros": 2_000_000_000, "reason": "提额"},
        headers=idp.headers(*MAKER),
    )
    assert r.status_code == 409  # 逾期停用期间不能改授信

    # 核销：部分到账仍停用；超额、复用流水号被拒；结清后恢复原授信
    url = f"/api/v1/statements/{statement['id']}/settle-requests"

    async def settle(amount: int, reference: str) -> int:
        body = {"received_micros": amount, "bank_reference": reference, "reason": "到账"}
        request = await client.post(url, json=body, headers=fin1)
        assert (await _approve(client, request, fin1)).status_code == 403  # 不能自己复核
        code = (await _approve(client, request, fin2)).status_code
        if code != 200:  # 入账失败的审批单留在待审，由发起人撤回
            r = await client.post(f"/api/v1/approvals/{request.json()['id']}/cancel", headers=fin1)
            assert r.status_code == 200, r.text
        return code

    assert await settle(100_000_000, "BANK-S1") == 200
    assert (await _org_row(client, idp, org_id))["status"] == "overdue_suspended"
    assert await settle(30_000_000, "BANK-S2") == 422  # 超过未结清金额
    assert await settle(23_450_000, "BANK-S1") == 409  # 流水号已用
    assert await settle(23_450_000, "BANK-S3") == 200
    statement = (
        await client.get(f"/api/v1/customer-orgs/{org_id}/statements", headers=gus)
    ).json()[0]
    assert (statement["status"], statement["paid_micros"]) == ("settled", 123_450_000)
    org = await _org_row(client, idp, org_id)
    assert (org["status"], org["credit_limit_micros"], org["suspended_credit_limit_micros"]) == (
        "active",
        1_000_000_000,
        None,
    )
    r = await client.get(f"/api/v1/customer-orgs/{org_id}/balance", headers=fin1)
    assert r.json()["receivable_micros"] == 6_789  # 只剩零头

    # 下一期没有新消费：零头不足一分，不出账
    nxt = period.next
    run = await credit.issue_statements(sessionmaker, nxt, nxt.end + timedelta(hours=1))
    assert run.issued == [] and run.empty >= 1
    async with sessionmaker() as session:
        check = await ledger.reconcile(session)
    assert check.ok


async def test_overdue_waiver_restores(
    client: httpx.AsyncClient, idp: FakeIdP, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    fin1, fin2 = idp.headers("fin-1", ["finance"]), idp.headers("fin-2", ["finance"])
    org_id = await _org(client, idp, sessionmaker, "hal", 500_000_000)
    await _consume(sessionmaker, org_id, 50_000_000)
    period = Period.of(credit.today_bj())
    await credit.issue_statements(sessionmaker, period, period.end + timedelta(hours=1))
    await _make_overdue(sessionmaker, org_id)
    assert (await credit.overdue_guard(sessionmaker)).suspended == [org_id]
    statement = (await client.get("/api/v1/statements?status=issued", headers=fin1)).json()
    statement_id = next(s["id"] for s in statement if s["customer_org_id"] == org_id)
    url = f"/api/v1/statements/{statement_id}/waiver-requests"
    too_far = (credit.today_bj() + timedelta(days=120)).isoformat()
    request = await client.post(url, json={"waived_until": too_far, "reason": "x"}, headers=fin1)
    assert (await _approve(client, request, fin2)).status_code == 422
    await client.post(f"/api/v1/approvals/{request.json()['id']}/cancel", headers=fin1)
    until = (credit.today_bj() + timedelta(days=7)).isoformat()
    request = await client.post(
        url, json={"waived_until": until, "reason": "客户承诺下周付"}, headers=fin1
    )
    assert (await _approve(client, request, fin2)).status_code == 200
    org = await _org_row(client, idp, org_id)
    assert (org["status"], org["credit_limit_micros"]) == ("active", 500_000_000)
    assert (await credit.overdue_guard(sessionmaker)).suspended == []
    # 豁免期过后再次停用
    later = credit.today_bj() + timedelta(days=8)
    now = datetime.combine(later, time(12), tzinfo=BILLING_TZ).astimezone(UTC)
    assert (await credit.overdue_guard(sessionmaker, now)).suspended == [org_id]
