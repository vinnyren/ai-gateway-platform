"""仅在隔离的测试台写入合成工具链和信号，无上游请求。"""

import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import text

from portal_api import lens_replay, price_book
from portal_api.models import ApiToken, CustomerOrg, TokenStatus, UsageRecord


async def populate_lens(app: FastAPI, model: str) -> int:
    if app.state.settings.env != "e2e":
        raise RuntimeError("只支持测试环境")
    spans = []
    now = datetime.now(UTC) - timedelta(minutes=6)
    for i in range(3):
        trace = uuid.uuid4().hex
        root = secrets.token_hex(8)
        for j, tool in enumerate(["", "search_docs", "check_source", "format_report"]):
            spans.append(
                dict(
                    _tenant=None,
                    _linked=None,
                    trace_id=trace,
                    span_id=secrets.token_hex(8) if j else root,
                    parent_id=root if j else "",
                    session_ref="session-" + trace[:12],
                    operation="tool" if j else "chat",
                    model="" if j else model,
                    tool=tool,
                    started_at=(now + timedelta(minutes=i, seconds=j)).strftime(
                        "%Y-%m-%d %H:%M:%S.%f"
                    )[:-3],
                    duration_ms=110 + j * 25 if j else 6500 + i * 50,
                    failed=False,
                    roles=[] if j else ["user", "assistant"],
                    cost_micros=0 if j else 3500,
                    input_tokens=0 if j else 180,
                    output_tokens=0 if j else 110,
                )
            )
    async with app.state.sessionmaker() as s, s.begin():
        await lens_replay.register(s, app.state.clickhouse, spans)
        await app.state.clickhouse.insert("lens_span", spans)
        return int(
            await s.scalar(
                text("""INSERT INTO lens_signal(trace_id,span_id,category,model)
         VALUES (:trace,:root,'slow',:model) RETURNING id"""),
                dict(trace=trace, root=root, model=model),
            )
        )


def mount_gateway_fixtures(app: FastAPI, headers: Callable[[str, str], dict[str, str]]) -> None:
    @app.post("/e2e/staff/lens-cost", include_in_schema=False)
    async def lens_cost() -> None:
        """在独立测试库中构造成本上升和当期已结算调用，不改价格版本。"""
        if app.state.settings.env != "e2e":
            raise RuntimeError("只支持测试环境")
        rows = []
        async with app.state.sessionmaker() as session, session.begin():
            book = await price_book.latest(session)
            assert book is not None
            org = CustomerOrg(name="评测用例-" + uuid.uuid4().hex[:10])
            session.add(org)
            await session.flush()
            for index in range(8):
                current = index >= 4
                key = uuid.uuid4().hex
                stamp = datetime.now(UTC) - timedelta(hours=1 if current else 25)
                cost = 1000000 if current else 10
                rows.append(
                    dict(
                        call_id=key,
                        principal_kind="customer_org",
                        principal_id=str(org.id),
                        model="e2e-chat",
                        channel_id="lens-trial",
                        token_id="lens-cost",
                        succeeded=True,
                        cost_micros=cost,
                        cost_reported=True,
                        occurred_at=stamp.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                    )
                )
                if current:
                    session.add(
                        UsageRecord(
                            settle_key="lens:" + key,
                            call_id=key,
                            customer_org_id=org.id,
                            model="e2e-chat",
                            channel_id="lens-trial",
                            token_id="lens-cost",
                            usage={},
                            usage_source="real",
                            succeeded=True,
                            price_version=book.version,
                            price_tier="standard",
                            bill_micros=500000,
                            cost_micros=cost,
                            occurred_at=stamp,
                        )
                    )
        await app.state.clickhouse.insert("usage_event", rows)

    @app.post("/e2e/staff/gateway-fixture", include_in_schema=False)
    async def fixture() -> dict[str, Any]:
        tag = uuid.uuid4().hex[:8]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://portal/api/v1/",
            headers=headers("staff", "admin"),
        ) as c:
            dept = (
                (await c.post("departments", json={"name": "组织洞察-" + tag}))
                .raise_for_status()
                .json()
            )
            project = (
                (await c.post("departments/" + dept["id"] + "/projects", json={"name": "后台服务"}))
                .raise_for_status()
                .json()
            )
            (
                await c.post(
                    "channels",
                    json=dict(
                        name="test-" + tag,
                        model="e2e-chat",
                        provider="deepseek",
                        upstream_model="deepseek-chat",
                        compliance_level="official",
                        secret=secrets.token_hex(24),
                    ),
                )
            ).raise_for_status()
        async with app.state.sessionmaker() as s, s.begin():
            s.add_all(
                ApiToken(
                    alias=f"pagination-{tag}-{i}",
                    project_id=uuid.UUID(project["id"]),
                    department_id=uuid.UUID(dept["id"]),
                    status=TokenStatus.ACTIVE,
                )
                for i in range(101)
            )
        await app.state.clickhouse.insert(
            "usage_event",
            [
                dict(
                    call_id=str(uuid.uuid4()),
                    principal_kind="department",
                    principal_id=dept["id"],
                    project_id=project["id"],
                    channel_id=f"channel-{i}",
                    model="e2e-chat",
                    input_tokens=50,
                    succeeded=True,
                    cost_reported=1,
                    cost_micros=10000000 + i,
                    occurred_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                )
                for i in range(9)
            ],
        )
        return dict(
            project=project["id"], dept=dept["name"], signal=await populate_lens(app, "e2e-chat")
        )


async def populate_gateway(app: FastAPI, api: Callable[..., Any]) -> None:
    """配合现有 demo_workspace，在隔离演示站点生成可继续操作的目录和评测样本。"""
    await populate_lens(app, "aurora-chat")
    for entity in [
        {
            "kind": "organization",
            "id": "starlink",
            "alias": "starlink",
            "budget": {"max_budget": 600, "soft_budget": 500, "budget_duration": "1mo"},
        },
        {
            "kind": "team",
            "parent_org_id": "starlink",
            "id": "starlink-service",
            "alias": "客服中心",
            "budget": {"max_budget": 200, "budget_duration": "1mo"},
        },
        {
            "kind": "member",
            "parent_org_id": "starlink",
            "parent_team_ids": ["starlink-service"],
            "id": "starlink-001",
            "alias": "客服一组专员",
            "budget": {
                "max_budget": 50,
                "budget_duration": "1mo",
                "cap_policy": "pause_allow_increase",
            },
        },
    ]:
        await api(
            "/downstream/entities", "admin", dict(entity, action="create", note="演示客户入驻")
        )
    for spec in [
        dict(family="guard", name="safety", terms=["演示敏感词"]),
        dict(family="policy", name="security", guards=["gw_safety"]),
        dict(
            family="mcp",
            name="knowledge",
            tools=["search_docs", "check_source"],
            target="mcp.search",
            description="企业资料检索",
        ),
        dict(
            family="agent", name="research", target="agent.assistant", description="检索与核对助手"
        ),
        dict(family="pass", name="catalog", target="pass.catalog", method="GET"),
    ]:
        result = await api("/gateway/resources", "admin", dict(spec=spec, note="演示接入"), "PUT")
        if result["state"] != "published":
            raise RuntimeError("演示资源注册失败")
    await api("/lens/investigations", "admin", dict(hours=24, slow_ms=5000, model=""))
    versions = []
    for model, template in [
        ("atlas-reason", "为以下工单选择分类。{{input}}"),
        ("aurora-chat", "将工单分为支付、配置、售后，只返回类别。{{input}}"),
    ]:
        result = await api(
            "/lens/prompts",
            "admin",
            dict(name="客服分流", model=model, temperature=0, template=template),
        )
        versions.append(result["id"])
    await api("/lens/releases", "admin", dict(prompt_id=versions[0], previous_id=None))
    dataset = "工单分类样本"
    case = await api(
        "/lens/cases",
        "admin",
        dict(dataset=dataset, sample="账单付款后为什么仍显示待付", expected="支付"),
    )
    pair = dict(
        case_id=case["id"],
        baseline=dict(answer="售后", duration_ms=1540, cost_micros=3000),
        candidate=dict(answer="支付", duration_ms=890, cost_micros=2000),
    )
    await api(
        "/lens/evaluations",
        "admin",
        dict(
            dataset=dataset,
            baseline_id=versions[0],
            candidate_id=versions[1],
            mode="offline",
            pairs=[pair],
            min_quality=90,
        ),
    )
