"""门户主数据 → LiteLLM 的投影（方案 4.1、ADR-0002）。

规则：
- 部门 → team：team_id = dept-<部门 uuid>，确定性生成，ensure_team 幂等，可随时重放
- 客户组织 → team：team_id = org-<客户组织 uuid>，开户时建立；metadata 带价格等级，
  插件据此在快照里查售价（价格等级放在 team 上，改等级只需改一个 team，不必改每个 key）
- 令牌 → key：key_alias = 门户令牌 id。签发分三步：
  落库 pending → LiteLLM 签发 → 加行锁复查后回写 active。
  中途失败留下的 pending 由 reconcile_pending_tokens 收尾：LiteLLM 里若已有同名 key，
  因明文已丢失只能删掉，令牌标记为 failed，由用户重新签发。
- 并发约定：改令牌状态的各方（签发回写、吊销、对账）都先拿令牌行锁并复查状态，
  只有仍为 pending 时才可激活；签发回写发现已非 pending 时删除刚签发的 key。
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gw_contracts.events import CUSTOMER_ORG_FIELD
from gw_contracts.litellm_admin import IssuedKey, LiteLLMAdmin, TeamBudget
from gw_domain.money import MICRO_PER_YUAN
from portal_api import audit
from portal_api.models import ApiToken, CustomerOrg, Department, TokenStatus

SYSTEM_ACTOR = audit.Actor(subject="system:projection", realm="system")


def team_id_for(department_id: uuid.UUID) -> str:
    return f"dept-{department_id}"


def team_id_for_org(customer_org_id: uuid.UUID) -> str:
    return f"org-{customer_org_id}"


def team_budget(department: Department) -> TeamBudget | None:
    """微元 → LiteLLM 的元。仅在网关边界转换为 float，平台内部始终是整数微元。"""
    if department.budget_micros is None or department.budget_period is None:
        return None
    return TeamBudget(
        max_budget=department.budget_micros / MICRO_PER_YUAN,
        budget_duration=department.budget_period.value,
    )


async def project_department(admin: LiteLLMAdmin, department: Department) -> None:
    """以门户当前状态全量覆盖 team（名称、预算、内容留存开关），幂等。

    retain_content 由 LiteLLM 插件在 pre-call 钩子中读取（gateway_ext.content）。
    """
    await admin.ensure_team(
        team_id_for(department.id),
        department.name,
        metadata={"department_id": str(department.id), "retain_content": department.retain_content},
        budget=team_budget(department),
    )


async def project_customer_org(admin: LiteLLMAdmin, org: CustomerOrg) -> None:
    """以门户当前状态全量覆盖客户组织的 team，幂等。客户组织不用 LiteLLM 原生预算（ADR-0009）。"""
    await admin.ensure_team(
        team_id_for_org(org.id),
        org.name,
        metadata={
            CUSTOMER_ORG_FIELD: str(org.id),
            "kind": "customer",
            "price_tier": org.price_tier,
        },
    )


def token_snapshot(token: ApiToken) -> dict[str, object]:
    """审计用快照：不含任何密钥材料。"""
    if token.customer_org_id is not None:
        return {
            "customer_org_id": token.customer_org_id,
            "member_id": token.member_id,
            "alias": token.alias,
            "models": list(token.models),
            "status": token.status,
        }
    return {
        "department_id": token.department_id,
        "employee_id": token.employee_id,
        "project_id": token.project_id,
        "alias": token.alias,
        "models": list(token.models),
        "status": token.status,
    }


async def issue_key(
    admin: LiteLLMAdmin, token: ApiToken, *, daily_fuse_micros: int | None = None
) -> IssuedKey:
    if token.customer_org_id is not None:
        # 客户组织靠预扣控额（ADR-0009）；key 上只设宽松的日熔断上限，防预扣失效时无限透支
        return await admin.generate_key(
            str(token.id),
            team_id_for_org(token.customer_org_id),
            models=list(token.models),
            metadata={
                "token_id": str(token.id),
                CUSTOMER_ORG_FIELD: str(token.customer_org_id),
                "member_id": str(token.member_id),
                "kind": "customer",
            },
            budget=(
                TeamBudget(max_budget=daily_fuse_micros / MICRO_PER_YUAN, budget_duration="1d")
                if daily_fuse_micros
                else None
            ),
        )
    assert token.department_id is not None
    return await admin.generate_key(
        str(token.id),
        team_id_for(token.department_id),
        models=list(token.models),
        metadata={
            "token_id": str(token.id),
            "department_id": str(token.department_id),
            "employee_id": str(token.employee_id),
            "project_id": str(token.project_id) if token.project_id else None,
            "kind": "internal",
        },
    )


async def reconcile_pending_tokens(
    sessionmaker: async_sessionmaker[AsyncSession],
    admin: LiteLLMAdmin,
    older_than: timedelta = timedelta(minutes=5),
) -> int:
    """把超时仍为 pending 的令牌收尾为 failed，并删除 LiteLLM 中可能残留的 key。返回处理条数。"""
    cutoff = datetime.now(UTC) - older_than
    async with sessionmaker() as session:
        ids = (
            await session.scalars(
                select(ApiToken.id).where(
                    ApiToken.status == TokenStatus.PENDING, ApiToken.created_at < cutoff
                )
            )
        ).all()
    done = 0
    for token_id in ids:
        # 持行锁复查后再做删除：签发回写也要拿同一把行锁，两者串行。
        # 若这里先收尾为 failed，随后完成的签发会看到非 pending 并自行删除新 key
        async with sessionmaker() as session, session.begin():
            token = await session.get(ApiToken, token_id, with_for_update=True)
            if token is None or token.status != TokenStatus.PENDING:
                continue
            orphan = await admin.find_key_hash(str(token_id))
            if orphan:
                await admin.delete_keys([orphan])
            before = token_snapshot(token)
            token.status = TokenStatus.FAILED
            await audit.append(
                session,
                SYSTEM_ACTOR,
                "token.reconcile_failed",
                "api_token",
                str(token.id),
                before=before,
                after=token_snapshot(token),
                note="orphan key deleted" if orphan else None,
            )
            done += 1
    return done
