"""P3 订阅实验的串联实测与授权隔离（方案 12.2 出口标准、ADR-0018）。

在门户 API 的 Pod 内执行（读取 Pod 的 PORTAL_* 环境变量）：

    python - <CLIProxyAPI 地址> <CLIProxyAPI 客户端 key> < experiment_probe.py

1. 用门户的渠道代码建一条内部实验渠道（exp/ 模型，凭证加密入库）并投影到 LiteLLM
2. 建一个开通实验权限的部门并投影 team，签发部门令牌
3. 串联：部门令牌 → LiteLLM → CLIProxyAPI → 假上游，非流式与流式都要拿到假上游的回复
4. 隔离：客户组织 team（只有 gw-public）的令牌调用 exp/ 模型被拒（403）
5. 渠道投影在 LiteLLM 里的形态：模型名、access group、指向 CLIProxyAPI
"""

import asyncio
import sys
import uuid
from typing import NoReturn

import httpx

from gw_contracts.events import CUSTOMER_ORG_FIELD
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.catalog import EXPERIMENT_GROUP, ComplianceLevel, Provider
from portal_api import channels
from portal_api.db import make_engine, make_sessionmaker
from portal_api.models import ApiToken, Channel, Department, Employee
from portal_api.projection import issue_key, project_department, team_id_for
from portal_api.settings import Settings

REPLY = "E2E-CHAIN-OK"


def fail(message: str) -> NoReturn:
    raise SystemExit(f"FAIL: {message}")


async def main(cpa_url: str, cpa_key: str) -> None:
    settings = Settings()
    engine = make_engine(settings.database_url)
    sessionmaker = make_sessionmaker(engine)
    litellm = LiteLLMAdmin.create(
        settings.litellm_base_url, settings.litellm_master_key.get_secret_value()
    )
    box = channels.SecretBox.from_settings(settings)
    if box is None:
        fail("PORTAL_CHANNEL_KEK 未配置")
    suffix = uuid.uuid4().hex[:8]
    model = f"exp/e2e-claude-{suffix}"
    try:
        # 1. 内部实验渠道
        channel = Channel(
            id=uuid.uuid4(),
            name=f"cpa-e2e-{suffix}",
            model=model,
            compliance_level=ComplianceLevel.INTERNAL_EXPERIMENT,
            provider=Provider.OPENAI_COMPATIBLE,
            upstream_model="claude-sonnet-4-5",
            base_url=f"{cpa_url}/v1",
            created_by="e2e",
        )
        channel.secret_kek, channel.secret_sealed = box.seal(channel.id, cpa_key)
        async with sessionmaker() as session, session.begin():
            session.add(channel)
        error = await channels.project(sessionmaker, litellm, box, channel.id)
        if error is not None:
            fail(f"渠道投影失败：{error}")
        deployment = await litellm.deployment(channel.name)
        if deployment is None:
            fail("LiteLLM 里没有渠道部署")
        if (deployment["model_name"], deployment["model_info"]["access_groups"]) != (
            model,
            [EXPERIMENT_GROUP],
        ):
            fail(f"部署形态不对：{deployment['model_name']} {deployment['model_info']}")
        print(f"渠道 {channel.name} 已投影：{model} → {cpa_url}（{EXPERIMENT_GROUP}）")

        # 2. 开通实验权限的部门与令牌
        async with sessionmaker() as session, session.begin():
            dept = Department(
                id=uuid.uuid4(), name=f"e2e-实验部门-{suffix}", experiment_access=True
            )
            dept.litellm_team_id = team_id_for(dept.id)
            session.add(dept)
            employee = Employee(
                id=uuid.uuid4(),
                department_id=dept.id,
                idp_subject=f"e2e-exp-{suffix}",
                display_name="e2e",
            )
            session.add(employee)
            await session.flush()
            token = ApiToken(
                id=uuid.uuid4(),
                department_id=dept.id,
                employee_id=employee.id,
                alias="e2e-exp",
                models=[],
            )
            session.add(token)
        await project_department(litellm, dept)
        internal = (await issue_key(litellm, token)).plaintext

        # 3. 串联：非流式与流式
        body = {"model": model, "messages": [{"role": "user", "content": "ping"}]}
        async with httpx.AsyncClient(base_url=settings.litellm_base_url, timeout=60) as http:
            auth = {"Authorization": f"Bearer {internal}"}
            r = await http.post("/v1/chat/completions", json=body, headers=auth)
            if r.status_code != 200 or REPLY not in r.text:
                fail(f"串联调用失败 {r.status_code}: {r.text[:300]}")
            usage = r.json().get("usage") or {}
            if not usage.get("prompt_tokens") or not usage.get("completion_tokens"):
                fail(f"没有回传上游 usage：{usage}")
            stream = await http.post(
                "/v1/chat/completions", json=body | {"stream": True}, headers=auth
            )
            if stream.status_code != 200 or REPLY not in stream.text:
                fail(f"串联流式调用失败 {stream.status_code}: {stream.text[:300]}")
            print("串联实测：LiteLLM → CLIProxyAPI → 上游，非流式与流式都通，回传 usage")

            # 4. 客户组织 team：只有 gw-public
            org = f"org-e2e-{suffix}"
            await litellm.ensure_team(
                org, "e2e 客户", models=["gw-public"], metadata={"kind": "customer"}
            )
            customer = await litellm.generate_key(
                str(uuid.uuid4()),
                org,
                models=[],
                metadata={"kind": "customer", "token_id": "e2e", CUSTOMER_ORG_FIELD: org},
            )
            r = await http.post(
                "/v1/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {customer.plaintext}"},
            )
            if r.status_code != 403:
                fail(f"客户组织令牌调到了实验模型：{r.status_code} {r.text[:300]}")
            await litellm.delete_keys([customer.key_hash])
            print("授权隔离：客户组织令牌调用实验模型被拒（403）")
    finally:
        await litellm.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
