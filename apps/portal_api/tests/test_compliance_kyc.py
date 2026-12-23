"""合规确认单（签齐才能打开开户开关）与实名核验（本地校验、核验接口、人工审核、一证一组织）。"""

import base64
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from portal_fakes import FakeIdP, FakeLiteLLM, sign_checklist
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_domain.identity import credit_code_check, resident_id_check
from portal_api import kyc
from portal_api.main import create_app
from portal_api.models import AuditLog, KycSubmission
from portal_api.settings import Settings

ALICE_ID = "11010519491231002X"
BOB_ID = "44030419900307" + "001"
BOB_ID += resident_id_check(BOB_ID)
CREDIT_CODE = "91110000600037341"
CREDIT_CODE += credit_code_check(CREDIT_CODE)


def kyc_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "kyc_provider": "sandbox",
        "kyc_kek": "k1:" + base64.b64encode(b"k" * 32).decode(),
        "kyc_digest_key": "d" * 32,
        "content_retention_months": 6,
    }
    values.update(overrides)
    return Settings(**values)


class CountingVerifier(kyc.SandboxVerifier):
    def __init__(self) -> None:
        self.calls = 0

    async def verify(self, subject: kyc.Subject) -> kyc.Outcome:
        self.calls += 1
        return await super().verify(subject)


@pytest.fixture
def staff(idp: FakeIdP) -> dict[str, dict[str, str]]:
    return {
        "ops": idp.headers("ops-1", ["operations"]),
        "compliance": idp.headers("cmp-1", ["compliance"]),
        "admin": idp.headers("adm-1", ["platform_admin"]),
    }


@pytest.fixture
async def app_client(
    sessionmaker: async_sessionmaker[AsyncSession], idp: FakeIdP, litellm: FakeLiteLLM
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    app = create_app(
        kyc_settings(),
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
        payment_gateways={},
    )
    app.state.kyc_verifier = CountingVerifier()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://portal"
    ) as c:
        yield app, c


async def _signup(client: httpx.AsyncClient, idp: FakeIdP, sub: str) -> str:
    r = await client.post(
        "/api/v1/customer-orgs",
        json={"org_name": f"{sub} 科技", "display_name": sub},
        headers=idp.customer_headers(sub),
    )
    assert r.status_code == 201, r.text
    org_id: str = r.json()["id"]
    return org_id


async def _submit(
    client: httpx.AsyncClient, idp: FakeIdP, sub: str, org_id: str, **body: Any
) -> httpx.Response:
    payload = {"subject_type": "individual", "name": "张三", "id_number": ALICE_ID} | body
    return await client.post(
        f"/api/v1/customer-orgs/{org_id}/kyc", json=payload, headers=idp.customer_headers(sub)
    )


# ---- 合规确认单 ----


async def test_onboarding_needs_full_checklist_and_revoke_closes_it(
    app_client: tuple[Any, httpx.AsyncClient], staff: dict[str, dict[str, str]]
) -> None:
    _, client = app_client
    checklist = (await client.get("/api/v1/compliance/checklist", headers=staff["ops"])).json()
    assert not checklist["ready"] and checklist["retention_months"] == 6
    assert len(checklist["missing"]) == len(checklist["items"]) == 7

    enable = {"enabled": True, "note": "开放"}
    r = await client.put("/api/v1/onboarding", json=enable, headers=staff["compliance"])
    assert r.status_code == 409 and "checklist incomplete" in r.text

    # 只有合规能签；数值项必须带值、且等于部署配置的留存期限
    sign = {"reference": "京B2-20260001", "note": "已核对原件"}
    url = "/api/v1/compliance/checklist/icp_license"
    assert (await client.put(url, json=sign, headers=staff["ops"])).status_code == 403
    assert (await client.put(url, json=sign, headers=staff["admin"])).status_code == 403
    r = await client.put(url, json=sign | {"value": 3}, headers=staff["compliance"])
    assert r.status_code == 422
    retention = "/api/v1/compliance/checklist/content_retention_period"
    r = await client.put(retention, json=sign, headers=staff["compliance"])
    assert r.status_code == 422
    r = await client.put(retention, json=sign | {"value": 12}, headers=staff["compliance"])
    assert r.status_code == 409 and "6 months" in r.text
    r = await client.put(
        "/api/v1/compliance/checklist/no_such_item", json=sign, headers=staff["compliance"]
    )
    assert r.status_code == 404

    await sign_checklist(client, staff["compliance"])
    checklist = (await client.get("/api/v1/compliance/checklist", headers=staff["ops"])).json()
    assert checklist["ready"] and checklist["missing"] == []
    assert all(item["signed_by"] == "cmp-1" for item in checklist["items"])
    r = await client.put("/api/v1/onboarding", json=enable, headers=staff["compliance"])
    assert r.status_code == 200 and r.json()["enabled"]

    r = await client.post(
        "/api/v1/compliance/checklist/genai_service_filing/revoke",
        json={"note": "备案被注销"},
        headers=staff["compliance"],
    )
    assert r.status_code == 200 and r.json() == {"onboarding_closed": True}
    assert not (await client.get("/api/v1/onboarding", headers=staff["ops"])).json()["enabled"]
    checklist = (await client.get("/api/v1/compliance/checklist", headers=staff["ops"])).json()
    assert checklist["missing"] == ["genai_service_filing"]
    r = await client.post(
        "/api/v1/compliance/checklist/genai_service_filing/revoke",
        json={"note": "again"},
        headers=staff["compliance"],
    )
    assert r.status_code == 409


async def test_changed_retention_config_blocks_onboarding(
    sessionmaker: async_sessionmaker[AsyncSession],
    idp: FakeIdP,
    litellm: FakeLiteLLM,
    app_client: tuple[Any, httpx.AsyncClient],
    staff: dict[str, dict[str, str]],
) -> None:
    """签字后部署把留存期限改了：签字不再有效，开关打不开。"""
    _, client = app_client
    await sign_checklist(client, staff["compliance"])
    assert (
        await client.put(
            "/api/v1/onboarding",
            json={"enabled": True, "note": "原配置已启用"},
            headers=staff["compliance"],
        )
    ).status_code == 200
    org_id = await _signup(client, idp, "alice")
    assert (await _submit(client, idp, "alice", org_id)).is_success
    app = create_app(
        kyc_settings(content_retention_months=3),
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
        payment_gateways={},
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://portal"
    ) as other:
        checklist = (await other.get("/api/v1/compliance/checklist", headers=staff["ops"])).json()
        assert checklist["retention_mismatch"] and not checklist["ready"]
        assert not checklist["onboarding_enabled"]
        assert not (await other.get("/api/v1/onboarding", headers=staff["ops"])).json()["enabled"]
        rejected = await other.post(f"/api/v1/customer-orgs/{org_id}/open", headers=staff["ops"])
        assert rejected.status_code == 409 and "onboarding" in rejected.text
        assert not litellm.teams
        r = await other.put(
            "/api/v1/onboarding",
            json={"enabled": True, "note": "x"},
            headers=staff["compliance"],
        )
        assert r.status_code == 409 and "retention" in r.text


# ---- 实名 ----


async def test_individual_verified_by_sandbox(
    app_client: tuple[Any, httpx.AsyncClient],
    idp: FakeIdP,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    _, client = app_client
    org_id = await _signup(client, idp, "alice")
    status_url = f"/api/v1/customer-orgs/{org_id}/kyc"
    initial = (await client.get(status_url, headers=idp.customer_headers("alice"))).json()
    assert initial == {"kyc_status": "none", "accepting": True, "latest": None}

    # 员工与其他组织的人不能替组织提交
    r = await client.post(
        status_url,
        json={"subject_type": "individual", "name": "张三", "id_number": ALICE_ID},
        headers=staff["compliance"],
    )
    assert r.status_code == 403
    await _signup(client, idp, "mallory")
    assert (await _submit(client, idp, "mallory", org_id)).status_code == 403

    bad = await _submit(client, idp, "alice", org_id, id_number="110105194912310021")
    assert bad.status_code == 422 and "校验位" in bad.text and "110105" not in bad.text
    r = await _submit(client, idp, "alice", org_id, legal_rep_name="李四")
    assert r.status_code == 422

    r = await _submit(client, idp, "alice", org_id, id_number="１１０１０５19491231002x")
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["status"], body["provider"], body["id_masked"]) == (
        "verified",
        "sandbox",
        "110***********002X",
    )
    assert ALICE_ID not in r.text
    got = (await client.get(status_url, headers=idp.customer_headers("alice"))).json()
    assert got["kyc_status"] == "verified" and got["latest"]["id"] == body["id"]
    org = (await client.get(f"/api/v1/customer-orgs/{org_id}", headers=staff["ops"])).json()
    assert org["kyc_status"] == "verified"
    assert (await _submit(client, idp, "alice", org_id)).status_code == 409

    # 库里没有明文证件号，审计里也没有
    async with sessionmaker() as session:
        row = await session.get(KycSubmission, uuid.UUID(body["id"]))
        assert row is not None and ALICE_ID.encode() not in row.id_sealed
        assert ALICE_ID not in row.id_digest
        logs = (await session.scalars(select(AuditLog))).all()
        assert logs and all(ALICE_ID not in repr((log.before, log.after, log.note)) for log in logs)


async def test_one_certificate_one_org_without_calling_the_verifier(
    app_client: tuple[Any, httpx.AsyncClient], idp: FakeIdP
) -> None:
    app, client = app_client
    first = await _signup(client, idp, "alice")
    assert (await _submit(client, idp, "alice", first)).json()["status"] == "verified"
    calls = app.state.kyc_verifier.calls

    second = await _signup(client, idp, "alice2")
    r = await _submit(client, idp, "alice2", second, name="张三")
    assert r.status_code == 201
    assert (r.json()["status"], r.json()["reason"]) == ("rejected", kyc.DUPLICATE_REASON)
    assert app.state.kyc_verifier.calls == calls
    # 驳回后可以用自己的证件重新提交
    r = await _submit(client, idp, "alice2", second, name="王五", id_number=BOB_ID)
    assert r.json()["status"] == "verified"


async def test_rejections_count_toward_daily_limit(
    app_client: tuple[Any, httpx.AsyncClient], idp: FakeIdP
) -> None:
    _, client = app_client
    org_id = await _signup(client, idp, "alice")
    for _ in range(5):
        r = await _submit(client, idp, "alice", org_id, name="张三不符")
        assert (r.status_code, r.json()["status"]) == (201, "rejected")
        assert r.json()["reason"] == "姓名与证件号不一致"
    r = await _submit(client, idp, "alice", org_id)
    assert r.status_code == 429


async def test_enterprise_requires_legal_representative(
    app_client: tuple[Any, httpx.AsyncClient], idp: FakeIdP
) -> None:
    _, client = app_client
    org_id = await _signup(client, idp, "acme")
    company = {"subject_type": "enterprise", "name": "示例科技有限公司", "id_number": CREDIT_CODE}
    r = await _submit(client, idp, "acme", org_id, **company)
    assert r.status_code == 422 and "法定代表人" in r.text
    r = await _submit(client, idp, "acme", org_id, **company, legal_rep_name="赵六")
    assert r.status_code == 201
    assert (r.json()["status"], r.json()["legal_rep_name"]) == ("verified", "赵六")


async def test_manual_review_then_open(
    app_client: tuple[Any, httpx.AsyncClient],
    idp: FakeIdP,
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """核验接口未接入：提交待审核 → 合规审核通过 → 签齐确认单、开开关 → 开户。"""
    app, client = app_client
    app.state.kyc_verifier = None
    org_id = await _signup(client, idp, "alice")
    r = await _submit(client, idp, "alice", org_id)
    assert (r.status_code, r.json()["status"], r.json()["provider"]) == (201, "pending", "manual")
    submission = r.json()["id"]
    assert (await _submit(client, idp, "alice", org_id)).status_code == 409

    pending = await client.get("/api/v1/kyc-submissions?status=pending", headers=staff["ops"])
    assert [s["id"] for s in pending.json()] == [submission]
    decision = f"/api/v1/kyc-submissions/{submission}/decision"
    approve = {"approve": True, "note": "已核对身份证正反面"}
    assert (await client.post(decision, json=approve, headers=staff["ops"])).status_code == 403
    r = await client.post(
        decision, json={"approve": False, "note": "x"}, headers=staff["compliance"]
    )
    assert r.status_code == 422

    # 解密证件号：仅合规、须写事由、入审计
    reveal = f"/api/v1/kyc-submissions/{submission}/reveal"
    assert (
        await client.post(reveal, json={"note": "核对"}, headers=staff["ops"])
    ).status_code == 403
    r = await client.post(reveal, json={"note": "人工审核核对"}, headers=staff["compliance"])
    assert r.status_code == 200 and r.json()["id_number"] == ALICE_ID

    r = await client.post(decision, json=approve, headers=staff["compliance"])
    assert r.status_code == 200 and r.json()["status"] == "verified"
    # 人工审核结果是异步的：组织收到站内信
    r = await client.get(
        f"/api/v1/customer-orgs/{org_id}/notifications", headers=idp.customer_headers("alice")
    )
    assert [n["kind"] for n in r.json()["items"]] == ["kyc_verified"]
    assert (
        await client.post(decision, json=approve, headers=staff["compliance"])
    ).status_code == 409

    open_url = f"/api/v1/customer-orgs/{org_id}/open"
    r = await client.post(open_url, headers=staff["ops"])
    assert r.status_code == 409 and "onboarding" in r.text
    await sign_checklist(client, staff["compliance"])
    r = await client.put(
        "/api/v1/onboarding", json={"enabled": True, "note": "开放"}, headers=staff["compliance"]
    )
    assert r.status_code == 200
    r = await client.post(open_url, headers=staff["ops"])
    assert r.status_code == 200 and r.json()["status"] == "active"

    async with sessionmaker() as session:
        actions = [
            log.action
            for log in (
                await session.scalars(select(AuditLog).where(AuditLog.resource_id == submission))
            ).all()
        ]
    assert actions == ["kyc.submit", "kyc.reveal", "kyc.decide"]


async def test_manual_approval_of_an_already_verified_certificate_rejects(
    app_client: tuple[Any, httpx.AsyncClient],
    idp: FakeIdP,
    staff: dict[str, dict[str, str]],
) -> None:
    """两个组织用同一证件都在待审核：先批的通过，后批的记为驳回，而不是报错留在待审。"""
    app, client = app_client
    app.state.kyc_verifier = None
    pending = []
    for sub in ("alice", "alice2"):
        org_id = await _signup(client, idp, sub)
        r = await _submit(client, idp, sub, org_id)
        assert r.json()["status"] == "pending"
        pending.append((org_id, r.json()["id"]))
    approve = {"approve": True, "note": "已核对"}
    first = await client.post(
        f"/api/v1/kyc-submissions/{pending[0][1]}/decision",
        json=approve,
        headers=staff["compliance"],
    )
    assert first.json()["status"] == "verified"
    second = await client.post(
        f"/api/v1/kyc-submissions/{pending[1][1]}/decision",
        json=approve,
        headers=staff["compliance"],
    )
    assert second.status_code == 200, second.text
    assert (second.json()["status"], second.json()["reason"]) == ("rejected", kyc.DUPLICATE_REASON)
    got = await client.get(
        f"/api/v1/customer-orgs/{pending[1][0]}/kyc", headers=idp.customer_headers("alice2")
    )
    assert got.json()["kyc_status"] == "rejected"
    # 批的是通过，落库是驳回：通知按实际结果发，带上驳回原因
    r = await client.get(
        f"/api/v1/customer-orgs/{pending[1][0]}/notifications",
        headers=idp.customer_headers("alice2"),
    )
    [notice] = r.json()["items"]
    assert notice["kind"] == "kyc_rejected" and kyc.DUPLICATE_REASON in notice["body"]


async def test_verifier_outage_goes_to_review(
    app_client: tuple[Any, httpx.AsyncClient], idp: FakeIdP
) -> None:
    _, client = app_client
    org_id = await _signup(client, idp, "alice")
    r = await _submit(client, idp, "alice", org_id, name="张三超时")
    assert (r.status_code, r.json()["status"], r.json()["provider"]) == (201, "pending", "sandbox")


async def test_not_configured_refuses_submissions(
    sessionmaker: async_sessionmaker[AsyncSession], idp: FakeIdP, litellm: FakeLiteLLM
) -> None:
    app = create_app(
        kyc_settings(kyc_kek=""),
        sessionmaker=sessionmaker,
        token_verifier=idp.verifier(),
        litellm=litellm.admin(),
        payment_gateways={},
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://portal"
    ) as client:
        org_id = await _signup(client, idp, "alice")
        assert (await _submit(client, idp, "alice", org_id)).status_code == 503
        status_ = await client.get(
            f"/api/v1/customer-orgs/{org_id}/kyc", headers=idp.customer_headers("alice")
        )
        assert status_.json()["accepting"] is False


def test_sandbox_verifier_is_refused_in_prod() -> None:
    with pytest.raises(ValueError, match="prod"):
        kyc.build_verifier(kyc_settings(env="prod"))
    assert kyc.build_verifier(kyc_settings(kyc_provider="manual", env="prod")) is None


async def test_expiry_rechecks_before_every_open(
    app_client: tuple[Any, httpx.AsyncClient],
    staff: dict[str, dict[str, str]],
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    from sqlalchemy import text

    from portal_api import customer

    _, client = app_client
    path = "/api/v1/compliance/checklist"
    headers = staff["compliance"]
    data = {"note": "联调", "reference": "DOC"}
    assert (
        await client.put(
            path + "/icp_license",
            json=dict(**data, expires_at="2000-01-01T00:00:00Z"),
            headers=headers,
        )
    ).status_code == 422
    items = (await client.get(path, headers=headers)).json()["items"]
    for item in items:
        r = await client.put(
            path + "/" + item["key"],
            headers=headers,
            json=dict(
                **data, value=6 if item["numeric"] else None, expires_at="2098-01-01T00:00:00Z"
            ),
        )
        assert r.status_code == 200
    assert (
        await client.put(
            "/api/v1/onboarding", json={"enabled": True, "note": "检查"}, headers=headers
        )
    ).status_code == 200
    async with sessionmaker.begin() as session:
        assert await customer.onboarding_enabled(session, 6)
        await session.execute(
            text(
                "UPDATE compliance_signoff SET expires_at = now() - interval '1 day' "
                "WHERE item='icp_license'"
            )
        )
    async with sessionmaker.begin() as session:
        assert not await customer.onboarding_enabled(session, 6)
    assert (await client.get(path, headers=headers)).json()["missing"] == ["icp_license"]
