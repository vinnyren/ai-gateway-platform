"""为本机一次性演示库生成已对账样本、受控发布记录和验真偏差。只使用测试台注入的内存上游。"""

import secrets
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
from fastapi import FastAPI

from portal_api import budget_guard

Api = Callable[..., Awaitable[Any]]


async def populate(app: FastAPI, api: Api, today: date) -> str:
    if app.state.settings.env != "e2e" or not isinstance(
        getattr(app.state, "model_trial_transport", None), httpx.MockTransport
    ):
        raise RuntimeError("只允许在本地模拟服务运行")
    channels = {item["name"]: item for item in await api("/channels", method="GET")}
    channel = channels["demo-aurora-chat"]["id"]
    prefix = "/model-releases"
    connection = await api(
        prefix + "/connections",
        "admin",
        dict(name="极光-华北", channel_id=channel, secret=secrets.token_hex(20)),
    )
    pool = await api(
        prefix + "/pools",
        "admin",
        dict(name="企业试用池", connection_id=connection["id"], rpm=500, tpm=500000),
    )
    await api(
        prefix + "/bindings",
        "admin",
        dict(
            channel_id=channel,
            pool_id=pool["id"],
            contract="企业对话-v1",
            unit="tokens",
            rpm=90,
            tpm=120000,
        ),
    )
    catalog = await api(prefix, method="GET")
    binding = next(b for b in catalog["bindings"] if b["channel_id"] == channel)
    await api(
        prefix + "/bindings/" + channel + "/trial",
        "admin",
        dict(revision=binding["revision"], candidate="aurora-chat-v2"),
    )
    target = channels["demo-atlas-reason"]["id"]
    path = "/integrations/probes/" + target
    revision = await api(path + "/profiles", "admin", dict(revision=0, note="本地独立基准演练"))
    await api(
        path + "/runs", "admin", dict(revision=revision, note="版本偏差演练", scenario="mismatch")
    )
    await budget_guard.enforce(
        app.state.sessionmaker, app.state.litellm, app.state.clickhouse, today
    )
    month = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    path = "/governance/months/" + month
    report = await api(path, method="GET")
    lines = []
    groups = report["groups"]
    if len({item["department_id"] for item in groups}) < 2:
        raise RuntimeError("对账演示至少需要两个有用量的部门")
    # 各选一个部门，保留正数账单。即使两组偏差抵消，也必须分别拦截。
    groups.sort(key=lambda row: Decimal(row["estimated_yuan"]), reverse=True)
    second = next(
        i for i, row in enumerate(groups) if row["department_id"] != groups[0]["department_id"]
    )
    groups[1], groups[second] = groups[second], groups[1]
    for i, item in enumerate(groups):
        amount = Decimal(item["estimated_yuan"])
        amount += Decimal("0.10") if i == 0 else Decimal("-0.10") if i == 1 else Decimal(0)
        lines.append(
            dict(
                department_id=item["department_id"],
                channel_id=item["channel_id"],
                supplier="供应商-" + item["channel_id"],
                contract_version="V1",
                line_no=f"L-{i + 1:02d}",
                currency="CNY",
                original=f"{amount:.6f}",
                deduction="0",
                fx_rate="1",
                adjustment_reason="模拟账单，仅供复核",
            )
        )
    if lines:
        await api(
            path + "/invoice",
            "finance",
            dict(
                reference="DEMO-" + month,
                lines=lines,
                revision=report["revision"],
                note="两组相反差异，待核对凭证",
            ),
        )
    return str(target)
