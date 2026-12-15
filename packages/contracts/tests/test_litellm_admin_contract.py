"""LiteLLM Admin API 契约测试：对真实 LiteLLM 运行，升级 LiteLLM 时防止端点语义漂移。

需要 LITELLM_CONTRACT_URL 与 LITELLM_CONTRACT_KEY（master key），未设置则跳过。
CI 中由 deploy/litellm/smoke_test.sh 对派生镜像运行。
"""

import os
import uuid

import httpx
import pytest

from gw_contracts.litellm_admin import Deployment, LiteLLMAdmin, TeamBudget, hash_key
from gw_domain.catalog import EXPERIMENT_GROUP, PUBLIC_GROUP

URL = os.environ.get("LITELLM_CONTRACT_URL")
KEY = os.environ.get("LITELLM_CONTRACT_KEY", "")

pytestmark = pytest.mark.skipif(not URL, reason="LITELLM_CONTRACT_URL 未设置")


async def test_team_and_key_lifecycle() -> None:
    assert URL
    admin = LiteLLMAdmin.create(URL, KEY)
    try:
        team_id = f"dept-{uuid.uuid4()}"
        assert not await admin.team_exists(team_id)
        await admin.ensure_team(team_id, "契约测试", metadata={"department_id": team_id})
        await admin.ensure_team(team_id, "契约测试-改名")  # 重放幂等
        assert await admin.team_exists(team_id)

        # 部门预算：设置、修改、清除
        await admin.ensure_team(team_id, "契约测试", budget=TeamBudget(123.45, "1mo"))
        info = await admin.team_info(team_id)
        assert (info["max_budget"], info["budget_duration"]) == (123.45, "1mo")
        assert info["budget_reset_at"]
        await admin.ensure_team(team_id, "契约测试", budget=TeamBudget(10, "1d"))
        info = await admin.team_info(team_id)
        assert (info["max_budget"], info["budget_duration"]) == (10, "1d")
        await admin.ensure_team(team_id, "契约测试")
        info = await admin.team_info(team_id)
        assert (info["max_budget"], info["budget_duration"]) == (None, None)

        alias = str(uuid.uuid4())
        issued = await admin.generate_key(alias, team_id, models=[], metadata={"token_id": alias})
        assert issued.plaintext.startswith("sk-")
        assert issued.key_hash == hash_key(issued.plaintext)
        assert await admin.find_key_hash(alias) == issued.key_hash
        assert await admin.find_key_hash(str(uuid.uuid4())) is None

        await admin.delete_keys([issued.key_hash])
        assert await admin.find_key_hash(alias) is None
        await admin.delete_keys([issued.key_hash])  # 吊销幂等
    finally:
        await admin.aclose()


async def test_deployment_projection_and_access_groups() -> None:
    """渠道投影（cleanroom/channels.md）与 access group 授权（ADR-0018）在真实 LiteLLM 上的语义。"""
    assert URL
    admin = LiteLLMAdmin.create(URL, KEY)
    suffix = uuid.uuid4().hex[:8]
    model_id, model_name = f"contract-{suffix}", f"exp/contract-{suffix}"
    team_id = f"dept-{uuid.uuid4()}"
    try:
        desired = Deployment(
            model_id=model_id,
            model_name=model_name,
            litellm_params={
                "model": "openai/contract",
                "api_key": "not-used",
                "api_base": "http://upstream.invalid/v1",
                "mock_response": "exp-pong",
                "weight": 3,
                "order": 1,
                "input_cost_per_token": 2e-6,
                "output_cost_per_token": 8e-6,
            },
            model_info={"access_groups": [EXPERIMENT_GROUP], "gw_compliance_level": "x"},
        )
        await admin.ensure_deployment(desired)
        await admin.ensure_deployment(desired)  # 重放幂等（/model/new 遇到已有 id 会报错）
        got = await admin.deployment(model_id)
        assert got is not None and got["model_name"] == model_name
        assert got["model_info"]["access_groups"] == [EXPERIMENT_GROUP]
        params = got["litellm_params"]
        assert (params["weight"], params["order"], params["api_base"]) == (
            3,
            1,
            "http://upstream.invalid/v1",
        )
        assert params["input_cost_per_token"] == 2e-6  # 成本价写在 litellm_params 才生效

        # 去掉 api_base 与成本价：合并语义清不掉，ensure_deployment 删除重建
        trimmed = Deployment(
            model_id=model_id,
            model_name=model_name,
            litellm_params={
                "model": "openai/contract",
                "api_key": "not-used",
                "mock_response": "exp-pong",
                "weight": 5,
                "order": 2,
            },
            model_info=desired.model_info,
        )
        await admin.ensure_deployment(trimmed)
        params = (await admin.deployment(model_id) or {})["litellm_params"]
        assert params.get("api_base") is None and params.get("input_cost_per_token") is None
        assert (params["weight"], params["order"]) == (5, 2)

        # team 白名单只列组名：只有 gw-public 的 team 调不到实验组里的模型（空白名单＝全部模型）
        await admin.ensure_team(team_id, "契约测试", models=[PUBLIC_GROUP])
        assert (await admin.team_info(team_id))["models"] == [PUBLIC_GROUP]
        issued = await admin.generate_key(str(uuid.uuid4()), team_id, models=[], metadata={})
        body = {"model": model_name, "messages": [{"role": "user", "content": "hi"}]}
        async with httpx.AsyncClient(base_url=URL, timeout=30) as http:
            auth = {"Authorization": f"Bearer {issued.plaintext}"}
            denied = await http.post("/v1/chat/completions", json=body, headers=auth)
            assert denied.status_code == 403, denied.text
            await admin.set_team_models(team_id, [PUBLIC_GROUP, EXPERIMENT_GROUP])
            assert any(t["team_id"] == team_id for t in await admin.list_teams())
            allowed = await http.post("/v1/chat/completions", json=body, headers=auth)
            assert allowed.status_code == 200, allowed.text
        await admin.delete_keys([issued.key_hash])
    finally:
        await admin.delete_deployment(model_id)
        await admin.delete_deployment(model_id)  # 不存在视为成功
        assert await admin.deployment(model_id) is None
        await admin.aclose()
