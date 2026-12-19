"""仅用于独立演示库。通过管理 API 配置预算，合成前后两个观测窗口。"""

import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import FastAPI


async def populate_shuheng(
    app: FastAPI, api: Callable[..., Any], org: str, owner: str, member: str
) -> None:
    if app.state.settings.env != "e2e":
        raise RuntimeError("只支持隔离测试环境")
    base = "/customer-management/" + org
    note = "本地演示初始化"
    await api(
        base,
        "admin",
        dict(name=owner, attribution_alias="cloudlab", require_attribution=False, note=note),
        "PUT",
    )
    await api(base + "/teams", "admin", dict(name="客户服务组", code="service", note=note))
    team = (await api(base, "admin", None, "GET"))["teams"][0]
    await api(
        base + "/members/" + member,
        "admin",
        dict(
            display_name="许晴",
            attribution_alias="support",
            customer_team_id=team["id"],
            role="org_member",
            note=note,
        ),
        "PUT",
    )
    for subject, cap, rpm, tag in (
        (org, 2500, 120, None),
        (member, 500, 25, None),
        (org, 900, 60, "support"),
    ):
        await api(
            base + "/budgets/" + subject,
            "finance",
            dict(
                operation_id=str(uuid4()),
                expected_version=0,
                tag=tag,
                period="monthly",
                cap_micros=cap * 1000000,
                rpm=rpm,
                tpm=200000,
                webhook=False,
                note=note,
            ),
            "PUT",
        )
    model = "swift-code"
    now = datetime.now(UTC)
    spans = []
    for i in range(8):
        current = i >= 4
        spans.append(
            dict(
                trace_id=uuid4().hex,
                span_id=secrets.token_hex(8),
                parent_id="",
                session_ref="demo-service-" + ("today" if current else "yesterday"),
                operation="chat",
                model=model,
                tool="",
                roles=["user", "assistant"],
                started_at=(now - timedelta(hours=1 if current else 25, seconds=i * 90)).strftime(
                    "%Y-%m-%d %H:%M:%S.%f"
                )[:-3],
                duration_ms=950 if current else 90,
                failed=current and i != 7,
                cost_micros=300 if current else 100,
                input_tokens=260,
                output_tokens=75,
            )
        )
    await app.state.clickhouse.insert("lens_span", spans)
    versions = []
    for template in ["解答并检查计算题，只返回数值。{{input}}", "计算。{{input}}"]:
        v = await api(
            "/lens/prompts",
            "admin",
            dict(name="计算回归", model=model, temperature=0, template=template),
        )
        versions.append(v["id"])
    dataset = "离线计算回归"
    case = await api("/lens/cases", "admin", dict(dataset=dataset, sample="2+2", expected="4"))
    await api(
        "/lens/evaluations",
        "admin",
        dict(
            dataset=dataset,
            baseline_id=versions[0],
            candidate_id=versions[1],
            mode="offline",
            pairs=[
                dict(
                    case_id=case["id"],
                    baseline=dict(answer="4", duration_ms=90, cost_micros=100),
                    candidate=dict(answer="3", duration_ms=950, cost_micros=300),
                )
            ],
            min_quality=90,
        ),
    )
