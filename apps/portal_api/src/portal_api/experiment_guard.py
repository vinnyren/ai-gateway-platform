"""内部实验渠道隔离巡检（ADR-0018，方案 13 风险表「订阅号池误挂外部」的审计告警）。

核对三道硬规则在 LiteLLM 与 ClickHouse 里的实际状态，而不是门户自己的期望：
1. 部署：exp/ 模型只在 internal-experiment 组，internal-experiment 组里只有 exp/ 模型
2. team：客户组织 team 的白名单恰为 ["gw-public"]，部门 team 与其实验权限一致
   （不一致的按门户状态改回；白名单为空在 LiteLLM 里等于全部模型，同样算违规）
3. 客户组织令牌白名单与实际调用：不得出现 exp/ 模型或内部实验渠道

有任何违规即写一条审计并以非零退出，让 CronJob 告警；巡检本身失败（网关、ClickHouse 不可达）
同样非零退出，不能静默跳过。
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.clickhouse import ClickHouse
from gw_contracts.litellm_admin import LiteLLMAdmin
from gw_domain.catalog import (
    EXPERIMENT_GROUP,
    PUBLIC_GROUP,
    ComplianceLevel,
    is_experiment_model,
)
from portal_api import audit
from portal_api.models import ApiToken, Channel, TokenStatus
from portal_api.projection import expected_team_models

SYSTEM_ACTOR = audit.Actor(subject="system:experiment-guard", realm="system")
CALL_WINDOW = timedelta(hours=2)


@dataclass
class GuardReport:
    violations: list[str] = field(default_factory=list)
    fixed_teams: list[str] = field(default_factory=list)


def deployment_violations(deployments: list[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    for d in deployments:
        name = str(d.get("model_name") or "")
        info = d.get("model_info") or {}
        groups = list(info.get("access_groups") or [])
        dep_id = info.get("id")
        if is_experiment_model(name) and groups != [EXPERIMENT_GROUP]:
            found.append(f"deployment {dep_id} serves {name} with access groups {groups}")
        elif not is_experiment_model(name) and EXPERIMENT_GROUP in groups:
            found.append(f"deployment {dep_id} puts non-experiment model {name} in {groups}")
        if PUBLIC_GROUP in groups and EXPERIMENT_GROUP in groups:
            found.append(f"deployment {dep_id} is in both {PUBLIC_GROUP} and {EXPERIMENT_GROUP}")
    return found


async def _team_violations(
    sessionmaker: async_sessionmaker[AsyncSession], admin: LiteLLMAdmin, report: GuardReport
) -> None:
    async with sessionmaker() as session:
        expected = await expected_team_models(session)
    for team in await admin.list_teams():
        team_id = str(team.get("team_id"))
        want = expected.get(team_id)
        if want is None:
            continue
        actual = list(team.get("models") or [])
        if actual == want:
            continue
        # 比期望更宽（空＝全部、或多了实验组）是违规；更窄只是投影滞后，改回即可
        if not actual or (EXPERIMENT_GROUP in actual and EXPERIMENT_GROUP not in want):
            report.violations.append(f"team {team_id} models {actual} exceed {want}")
        await admin.set_team_models(team_id, want)
        report.fixed_teams.append(team_id)


async def _token_violations(session: AsyncSession) -> list[str]:
    rows = (
        await session.execute(
            select(ApiToken.id, ApiToken.models).where(
                ApiToken.customer_org_id.is_not(None), ApiToken.status == TokenStatus.ACTIVE
            )
        )
    ).all()
    return [
        f"customer token {token_id} whitelists {bad}"
        for token_id, models in rows
        if (bad := [m for m in models if is_experiment_model(m)])
    ]


async def _call_violations(
    ch: ClickHouse, experiment_channels: list[str], now: datetime
) -> list[str]:
    rows = await ch.query(
        "SELECT principal_id, groupUniqArray(model) AS models, count() AS calls FROM usage_event"
        " WHERE principal_kind = 'customer_org'"
        " AND occurred_at >= {since:DateTime64(3, 'UTC')}"
        " AND (startsWith(model, {prefix:String}) OR has({channels:Array(String)}, channel_id))"
        " GROUP BY principal_id",
        {
            "since": (now - CALL_WINDOW).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            "prefix": "exp/",
            "channels": "[" + ",".join(f"'{c}'" for c in experiment_channels) + "]",
        },
    )
    return [
        f"customer org {r['principal_id']} made {r['calls']} experiment calls ({r['models']})"
        for r in rows
    ]


async def run(
    sessionmaker: async_sessionmaker[AsyncSession],
    admin: LiteLLMAdmin,
    ch: ClickHouse,
    now: datetime | None = None,
) -> GuardReport:
    now = now or datetime.now(UTC)
    report = GuardReport()
    report.violations.extend(deployment_violations(await admin.list_deployments()))
    await _team_violations(sessionmaker, admin, report)
    async with sessionmaker() as session:
        report.violations.extend(await _token_violations(session))
        # 渠道名经 CHANNEL_NAME 校验，只含 [a-z0-9-]，可以直接拼进数组字面量
        experiment_channels = list(
            (
                await session.scalars(
                    select(Channel.name).where(
                        Channel.compliance_level == ComplianceLevel.INTERNAL_EXPERIMENT
                    )
                )
            ).all()
        )
    report.violations.extend(await _call_violations(ch, experiment_channels, now))
    if report.violations:
        async with sessionmaker() as session, session.begin():
            await audit.append(
                session,
                SYSTEM_ACTOR,
                "experiment_guard.violation",
                "experiment_guard",
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                after={"violations": report.violations, "fixed_teams": report.fixed_teams},
            )
    return report
