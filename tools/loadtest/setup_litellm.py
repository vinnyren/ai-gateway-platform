"""压测准备：经 LiteLLM 管理 API 写入假上游渠道、部门 team 与令牌，令牌明文写入文件。

team 与令牌走门户投影同一套客户端（gw_contracts.litellm_admin）和同样的 metadata 形状
（见 portal_api.projection），使插件在压测中走真实分支：结算事件、内容留存入队。

    uv run python tools/loadtest/setup_litellm.py --url http://localhost:4000 \\
        --master-key sk-... --upstream http://localhost:9000/v1 --teams 4 --keys 40 \\
        --out keys.txt

``--rpm`` 给每个令牌设 RPM 上限，用于多副本限流一致性测试（PoC 假设 #5）。
"""

from __future__ import annotations

import argparse
import asyncio
import uuid

from gw_contracts.litellm_admin import LiteLLMAdmin, TeamBudget

MODEL = "fake-chat"


async def ensure_model(admin: LiteLLMAdmin, upstream: str) -> None:
    """注册假上游渠道（store_model_in_db），带成本价，使插件拿到 response_cost。"""
    existing = await admin._call("GET", "/v2/model/info")
    if any(m.get("model_name") == MODEL for m in existing.get("data", [])):
        return
    await admin._call(
        "POST",
        "/model/new",
        json={
            "model_name": MODEL,
            "litellm_params": {
                "model": f"openai/{MODEL}",
                "api_base": upstream,
                "api_key": "not-used",
            },
            "model_info": {
                "id": f"loadtest-{MODEL}",
                "input_cost_per_token": 0.000002,
                "output_cost_per_token": 0.000008,
            },
        },
    )


async def provision(
    url: str,
    master_key: str,
    upstream: str,
    *,
    teams: int,
    keys: int,
    budget: float = 1_000_000.0,
    rpm: int = 0,
) -> list[str]:
    """写入渠道、team 与令牌，返回令牌明文。"""
    admin = LiteLLMAdmin.create(url, master_key, timeout=60)
    try:
        await ensure_model(admin, upstream)
        team_ids = []
        for _ in range(teams):
            dept = uuid.uuid4()
            await admin.ensure_team(
                f"dept-{dept}",
                f"压测部门 {str(dept)[:8]}",
                metadata={"department_id": str(dept), "retain_content": True},
                budget=TeamBudget(max_budget=budget, budget_duration="30d"),
            )
            team_ids.append((f"dept-{dept}", dept))
        out = []
        for i in range(keys):
            team_id, dept = team_ids[i % len(team_ids)]
            token_id = uuid.uuid4()
            metadata = {
                "token_id": str(token_id),
                "department_id": str(dept),
                "employee_id": str(uuid.uuid4()),
                "project_id": None,
                "kind": "internal",
            }
            if rpm:
                data = await admin._call(
                    "POST",
                    "/key/generate",
                    json={
                        "key_alias": str(token_id),
                        "team_id": team_id,
                        "models": [MODEL],
                        "metadata": metadata,
                        "rpm_limit": rpm,
                    },
                )
                out.append(str(data["key"]))
            else:
                issued = await admin.generate_key(
                    str(token_id), team_id, models=[MODEL], metadata=metadata
                )
                out.append(issued.plaintext)
        return out
    finally:
        await admin.aclose()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", required=True)
    p.add_argument("--master-key", required=True)
    p.add_argument("--upstream", required=True, help="假上游 OpenAI 兼容地址，含 /v1")
    p.add_argument("--teams", type=int, default=4)
    p.add_argument("--keys", type=int, default=40)
    p.add_argument("--budget", type=float, default=1_000_000.0, help="每个 team 的预算（元）")
    p.add_argument("--rpm", type=int, default=0, help="每个令牌的 RPM 上限，0 为不限")
    p.add_argument("--out", required=True)
    args = p.parse_args()
    keys = asyncio.run(
        provision(
            args.url,
            args.master_key,
            args.upstream,
            teams=args.teams,
            keys=args.keys,
            budget=args.budget,
            rpm=args.rpm,
        )
    )
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(keys) + "\n")
    print(f"model={MODEL} teams={args.teams} keys={len(keys)} -> {args.out}")


if __name__ == "__main__":
    main()
