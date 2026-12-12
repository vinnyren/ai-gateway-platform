"""LiteLLM Admin API 契约测试：对真实 LiteLLM 运行，升级 LiteLLM 时防止端点语义漂移。

需要 LITELLM_CONTRACT_URL 与 LITELLM_CONTRACT_KEY（master key），未设置则跳过。
CI 中由 deploy/litellm/smoke_test.sh 对派生镜像运行。
"""

import os
import uuid

import pytest

from gw_contracts.litellm_admin import LiteLLMAdmin, TeamBudget, hash_key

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
